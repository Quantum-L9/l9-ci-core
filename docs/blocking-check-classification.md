# What Core may block a consumer merge on

Operator policy (2026-11-20): only checks that protect working or secure code
may block a pull request merge. Housekeeping never blocks. Secret scanning and
conflict markers stay blocking, and an INCOMPLETE result never passes.

Every step of `org-ci.yml`'s three jobs is listed below with its class: first the
one required job, `analyze` (its check name is `.l9/org-runtime-contract.yaml`
`entrypoint.required_check.name`), then `scanners` and `codeql`.
`tests/workflows/test_blocking_check_classification.py` fails when a step is
added, renamed or removed without a row here.

Semgrep is not among them. Operator decision 2026-11-21
([decision record](semgrep-runs-nightly.md), superseding row 23 for
Semgrep): Semgrep no longer judges pull requests, merge groups or pushes. Its
chain, with every planned instance, the SDK technical gate and its artifacts,
moved to `central-semgrep.yml`, which the nightly findings sink runs on each
repository's default branch; its findings go to code scanning and the rolling
nightly issue, never to a merge verdict.

Neither is the security scan. Operator decision 2026-11-21
([security-checks.md](security-checks.md)): `analyze` no longer waits for or
enforces a security job. gitleaks and pip-audit are steps of the `scanners` job
(section below); npm audit (opt-in, off) and bandit (advisory) run only in the
nightly sink.

Classes:

- **BLOCKING_CORRECTNESS**: protects working code, or the integrity of what is
  evaluated. It may fail the job.
- **BLOCKING_SECURITY**: protects secure code. It may fail the job.
- **HOUSEKEEPING**: drift or hygiene. It reports and never fails the job.
- **PLUMBING**: resolves inputs, installs pinned tools, routes or uploads
  artifacts. A failure is an infrastructure failure, and an evaluation that
  cannot run is INCOMPLETE, so it fails closed rather than passing.
- **PENDING**: class not yet decided; listed, and unchanged until it is.
- **SPLIT**: one step that carries both a blocking and an advisory part,
  described in its row.

| Step | Class | Why |
|---|---|---|
| Resolve central runtime class | PLUMBING | Selects the evaluation profile |
| Refuse a pull-request full-suite fallback | BLOCKING_CORRECTNESS | A pull request must be judged on its own event, never a substitute. A guard: it fires only when the variable `L9_CI_FULL_SUITE` or `L9_PR_SCOPE_STATUS` is set to a refusing value, and passes whenever both are unset |
| Judge pull-request test expense | BLOCKING_CORRECTNESS | A pull request is judged on the tests it would run (`test` under make-v1, `test-fast` under make-v2); an unreadable guard, an unreadable contract, a non-literal suite or a whole-tree selection blocks |
| Checkout immutable event revision | PLUMBING | Fixes the evaluated revision |
| Report toolchain alignment (advisory) | HOUSEKEEPING | Tool-version drift, the job's one report of it: each declaration annotated once and listed in the summary; a consumer finding never fails the job, only an unreadable Core lock does |
| Classify the change (CI-CLASS) | PLUMBING | Records the change's class (`tools/pr_class.py`, AGENTS.md §59); never fails the job: any error is class `code`, which runs every step below |
| Validate native push event context | BLOCKING_CORRECTNESS | A push evaluation must name the revision it judges |
| Resolve optional consumer metadata | PLUMBING | |
| Resolve central governance | PLUMBING | |
| Validate consumer waiver pointers | BLOCKING_CORRECTNESS | A consumer cannot waive what Core did not make waivable |
| Reuse a passing receipt | PLUMBING | RECEIPT-REUSE (AGENTS.md §76, docs/receipt-reuse.md): on a pull request or merge group, proves that an earlier run of the same pull request passed this exact verification (tree, Core revision, matrix leg, runner image) and, only then, skips repository verification and the steps that serve it; never fails the job: anything unproven is no reuse and verification runs. The enforce step accepts a skip only with a named source run |
| Set up Core's locked Python for repository verification | PLUMBING | Installs the lock's exact `python` (setup-python pinned by SHA) for the consumer's make phases; skipped with verification on a lean change (CI3, docs/campaigns/ci-fr01/VERIFY-VENV.md) |
| Isolate repository verification in a venv | BLOCKING_CORRECTNESS | Builds a venv from that interpreter without system or user site-packages and leads PATH with it; fails the job when its proof finds the venv reaching outside itself and the standard library, or the interpreter missing or not the locked version, since the consumer's phases would then not run in the environment Core declares (CI3) |
| Route apt package archives to the verification cache | PLUMBING | Cache errors only warn |
| Restore cached apt package archives | PLUMBING | |
| Run repository verification contract | PLUMBING | Records the result; the enforce step below decides |
| Inventory apt package archives | PLUMBING | |
| Save apt package archives | PLUMBING | |
| Write central CI summary | PLUMBING | |
| Upload the test phase coverage | PLUMBING | Uploads the Cobertura XML the final test phase wrote from its own run (CORE-COV; `l9-core-coverage-<run_id>-<run_attempt>-<matrix_id>`), for the consumer's Sonar step (run-sonar `coverage-artifact`); runs with `always()` and finds no file without failing (telemetry, never a gate; absent when the repository does not use pytest-cov) |
| Upload the phase durations | PLUMBING | Uploads `phase-durations.json` (`l9.core-phase-durations/v1`, CICV-M62 A-1), the durations repository verification measured, as its own artifact beside the receipt; runs with `always()` and finds no file without failing (telemetry, never a gate; absent when no phase ran) |
| Write the Analyze receipt | PLUMBING | Records the run (CORE-RECEIPT, #447, docs/analyze-receipt.md); runs with `always()`, writes a receipt in every case (counts `unknown` with a reason when there is no structured report) and fails only when Core at `github.workflow_sha` cannot be fetched, as the expense judge would. It also writes the RECEIPT-REUSE key (`l9-core-reuse-key.json`, §76) beside the receipt; a key that cannot be written only warns |
| Upload the Analyze receipt | PLUMBING | Uploads that receipt with `always()`; a receipt that cannot be uploaded fails the job (fail closed) |
| Confirm the Analyze receipt artifact | PLUMBING | Runs with `always()`; fails the job when the upload named no artifact, so a run without its receipt never ends green (fail closed) |
| Enforce repository verification | BLOCKING_CORRECTNESS | See the repository verification table |

## Repository verification (`run-repository-verification`)

| Check | Class | Why |
|---|---|---|
| Contract present and valid (V2 schema, facade bytes, `Repo.mk` ABI) | BLOCKING_CORRECTNESS | Without it the phases below are not the repository's declared execution |
| Unresolved merge-conflict blocks (#300) | BLOCKING_CORRECTNESS | Operator: stays blocking |
| `make setup`, `validate`, `check`, `test` | BLOCKING_CORRECTNESS | Whole phases for this campaign (CTO, 2026-11-21). Core cannot separate a consumer's formatting check from its lint and type checks inside `check`; see Backlog |
| Core-stamp: a Core-owned file modified or removed locally | BLOCKING_CORRECTNESS | Integrity: its bytes match neither Core nor the digest the record holds (`tools/l9_repo/stamp.py` `classify_stamp`) |
| Core-stamp: a Core-owned file merely behind Core | HOUSEKEEPING | Drift: the file still carries the bytes it was stamped with, Core added a file after the stamp, or the record is stale; reported as `::warning`, never fails |
| Infrastructure failure (registry unreadable, tool unavailable) | BLOCKING_CORRECTNESS | INCOMPLETE never passes |

## Scanners (`org-ci.yml` job `scanners`, the `Scanners (central Core)` check)

One job since P0 C.3. gitleaks, pip-audit, no-bytecode, sha-pins, actionlint and
Biome are steps of it, not checks of their own; each has its own verdict and runs
whatever the others concluded. Blocking, always reports, and judges incoming code
only: what the event adds or changes. An event with no base (a dispatch, the
promotion canary) is judged as each row says. Decision records:
[security-checks.md](security-checks.md), [biome-check.md](biome-check.md),
[hygiene-checks.md](hygiene-checks.md), [actionlint-check.md](actionlint-check.md).
npm audit and bandit are not here: they run in the nightly sink only.

| Step | Class | Why |
|---|---|---|
| Checkout (full history) | PLUMBING | The base and the commit range must resolve in the clone |
| Classify the change (CI-CLASS) | PLUMBING | As in `analyze`: never fails the job, any error is class `code` |
| Secret scan (gitleaks) | BLOCKING_SECURITY | gitleaks 8.24.3 (checksum-pinned) over `base..head` of a pull request or merge group, `before..after` of a push, the whole history otherwise; gitleaks' defaults plus the Core rules plus the repository's `[allowlist]` (repository `[[rules]]` are not copied; [gitleaks-core-rules.md](gitleaks-core-rules.md)); each finding annotated at file and line by rule and commit, its value never printed; an unresolvable range or a scanner error fails as INCOMPLETE |
| Detect project languages | PLUMBING | No Python project: pip-audit says "not applicable: no Python project" |
| Set up Python | PLUMBING | |
| Python dependency audit (pip-audit) | PLUMBING | A change that touches no manifest or lock ends here as "dependencies unchanged"; otherwise the full resolved lock is audited to a JSON report; an export or lock failure fails as INCOMPLETE |
| Judge the dependency audit | BLOCKING_SECURITY | A known vulnerability fails, each annotated at the lock file by package and advisory; an unreadable report fails |
| Check for tracked Python bytecode (blocking) | BLOCKING_CORRECTNESS | A tracked `*.pyc` / `*.pyo` / `*.pyd` or `__pycache__/` file the change brings in fails, annotated; no base: reported |
| Check action pins (blocking) | BLOCKING_SECURITY | A `uses:` in a changed workflow or action file not pinned by full SHA (or `@sha256:` for docker, or a frozen Core tag) fails, annotated at its line; no base: reported |
| Resolve actionlint's scope | PLUMBING | The changed workflow files, every workflow when an action definition changed or there is no base; none changed is a pass that says so, no workflow files is not applicable; an unresolvable base fails as INCOMPLETE |
| Install actionlint (toolchain-locked) | PLUMBING | |
| Run actionlint (blocking) | BLOCKING_CORRECTNESS | A finding in a changed file fails, annotated at file, line and column; with no base findings are warnings; an actionlint failure is never a pass |
| Resolve Biome's scope | PLUMBING | Names the files the event changes, or the whole tree with no base; an unresolvable base fails the step, never widens or narrows the scope silently |
| Install Biome (digest-locked central pin) | PLUMBING | Only when there is something to judge |
| Run Biome check (blocking) | BLOCKING_CORRECTNESS | `biome ci` lint and format of the changed files, the whole tree with no base; findings are annotated at file and line and fail the job; an infrastructure failure is never a pass. Splitting formatting out as housekeeping stays in the backlog below |
| Record the scanner verdicts (sidecar) | PLUMBING | Records each scanner's verdict as JSON and in the summary; runs with `always()` and judges nothing |
| Upload the scanner verdicts (sidecar) | PLUMBING | Uploads that record with `always()`; a record that cannot be uploaded fails the job |

## CodeQL (`org-ci.yml` job `codeql`, the `CodeQL` check)

Blocking at error / high. Always reports. Only what is on the lines the event
adds or modifies (AGENTS.md §60; [codeql-check.md](codeql-check.md)).

| Step | Class | Why |
|---|---|---|
| Checkout (full history) | PLUMBING | The base must be in the clone |
| Classify the change (CI-CLASS) | PLUMBING | As in `analyze`; selects the short path below only when no file of an analysed language changed |
| Resolve CodeQL's languages, base and changed lines | PLUMBING | The languages whose files the change touches (`actions` for workflow or action files) and its line spans; a base outside the clone fails as INCOMPLETE |
| Install CodeQL (checksum-pinned bundle) | PLUMBING | |
| Analyze with CodeQL (security-extended) | PLUMBING | The evaluated revision only, build-mode none; a language with no source has no results; any other CodeQL failure fails as INCOMPLETE |
| Judge CodeQL results on the changed lines (blocking at error / high) | BLOCKING_SECURITY | A result on a changed line at level error or security severity 7.0+ fails, annotated at file and line; other results there are warnings; results elsewhere are counted and left to the nightly; no base: nothing is new |
| Report no analysed-language change (CI-CLASS) | PLUMBING | The short path: says that CodeQL had nothing to analyse |

## Python lint (`org-python-lint.yml` job `python-lint`, the `Python lint (central Core)` check)

Founder decision 2026-12-22 ([python-lint-check.md](python-lint-check.md)):
blocking wherever the organization ruleset requires it, which is nowhere yet.
Always reports. The Python the event changes.

| Step | Class | Why |
|---|---|---|
| Check out the event revision | PLUMBING | Fixes the evaluated revision |
| Lint the changed Python | BLOCKING_CORRECTNESS | `ruff check` and `ruff format --check` under the repository's own pin and configuration, else Core's; findings are annotated and fail; no Python in the change is a pass that says so; a change it cannot judge fails |

## bandit (nightly only)

Advisory, not a pull-request check: `nightly-sink.yml` runs bandit 1.8.6 on the
whole default branch (tests excluded at any depth), sends its SARIF to code
scanning (`l9-central/bandit/`, listed in the rolling issue and never counted
by the ratchet) and keeps the full JSON report as an artifact.

## Backlog (rollout campaign)

- **Split formatting out of `make check`.** Making a consumer's formatting
  check advisory needs a Core-defined phase (for example `make format-check`)
  in the `l9.repo-execution/v2` contract, the generated facade and every
  consumer's `Repo.mk`: a contract change, out of this campaign (CTO,
  2026-11-21).
- **org-ci step two.** Advance org-ci's Core pins to this revision, run Biome
  as `checks: lint` (blocking) and `checks: format` (advisory), and pick up
  the Core-stamp split in repository verification.

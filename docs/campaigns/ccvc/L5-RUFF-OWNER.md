# CCVC L5 — Ruff owner (F-003)

Campaign CCVC, lane L5-RUFF-OWNER. This lane makes no workflow change. The
machine-readable matrix is [`L5-RUFF-OWNER.json`](L5-RUFF-OWNER.json) (schema
`l9.ccvc.l5-ruff-owner/v1`), enforced by
`tests/campaigns/test_ccvc_l5_ruff_owner.py`, which the required check collects
through `REPO_TEST_MODULES`.

`{required_check}` stands for the organization required check, named only in
`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name` (org-ci job
`analyze`).

## Verdict: DIFFERENT, on one event

**Equivalent wherever both run.** On pull_request into `main` and on
merge_group, the two Ruff executions match on every dimension: tool, version,
binary, configuration, effective settings, scope, revision tested, fail policy
and findings.

**One guarantee gap (G1).** Core does not run on pushes to Cursor-Governance
`main`. The native push-time run is therefore the only per-commit Ruff check of
landed `main` SHAs.

The native Ruff steps cannot be retired yet. Closing G1 needs no Core config
change (see Proposal).

## Subjects

| Side | Revision | What runs |
|---|---|---|
| Core | l9-ci-core `1c54b944978ccd1c502000dedceab1bebe805198` | `org-ci.yml` job `analyze` (`{required_check}`) → repository verification (`org-ci.yml:3176-3181`) → CG `make check` → `Repo.mk:168` → `ops/make/quality.mk:79-81`: `ruff check .`, `ruff format --check .` |
| CG native | Cursor-Governance `b9f48d1d1dd36e75f05265b6d9193be0fc0680d1` | `.github/workflows/l9-lint-test.yml` job `lint` (`Lint and Type Check`), steps `:99-102`: `uv run --frozen --no-build ruff check . --output-format=github`, `uv run --frozen --no-build ruff format --check .` |

Both sides read the same Cursor-Governance files. CG citations below are at
`b9f48d1d`; Core citations are at `1c54b944`.

## Equivalence matrix

| Dimension | Core (org-ci) | CG native | Equal |
|---|---|---|---|
| Ruff version | 0.16.1 (`pyproject.toml:42`, `uv.lock:2038-2039`) | 0.16.1, same pin | yes |
| Ruff binary | sha256 `455c163b…7e4f` | sha256 `455c163b…7e4f` | yes |
| Environment | uv 0.12.1 (`Repo.mk:165`), `uv sync --locked --no-build --managed-python --extra dev` (`ensure_uv_environment.sh:363`) | uv 0.13.8, `uv sync --locked --no-build --extra dev` on setup-python 3.12 (`l9-lint-test.yml:88-89`) | yes: the locked binary is identical |
| Config source | `pyproject.toml:86-117` | same | yes |
| Effective `check` settings | `ruff check --show-settings .`, 577 lines | identical after path normalisation | yes |
| Effective `format` settings | `ruff format --show-settings .` | identical | yes |
| Rule set | select E, F, I, UP; line-length 100; py312 | same | yes |
| Paths | `.` | `.` | yes |
| Exclusions | `exclude` / `extend-exclude` + `force-exclude` (`pyproject.toml:93-114`); `.gitignore` | same | yes (see note) |
| Operations | `check`, then `format --check`; stops at first failure | same, as separate steps | yes |
| Output | text | `--output-format=github` annotations | yes: presentation only |
| Fail policy | non-zero fails `make check` and `{required_check}` | non-zero fails the step and the job; Ruff steps have no `continue-on-error` (only mypy, `:109`) | yes |
| Blocking | `{required_check}` required by org ruleset 21895545 | `Lint and Type Check` required in CG main protection | yes |
| Revision | `github.sha` (`org-ci.yml:2812-2815`) | `github.sha` (`l9-lint-test.yml:59-62`) | yes |
| pull_request into `main` | yes (1,335 runs / 14 d) | yes | yes |
| merge_group | yes (317) | yes (317) | yes |
| pull_request into other bases | no | yes | **no — timing only (G2)** |
| push to `main` | **no** (0 runs / 14 d); Core nightly checks the tip daily | yes (335 / 14 d) | **no — guarantee gap (G1)** |
| schedule | Core nightly-full-suite `13 10 * * *` runs CG `make check` on the tip | `37 6 * * *` | yes: both re-check the tip |
| CI-CLASS lean skip | never for CG: mode `shadow` (`.l9/pr-classes.json:37-38`); the docs allowlist `docs/**` is Ruff-excluded anyway | not applicable | yes |

**Exclusions note.** CG's `exclude` replaces Ruff's default excludes, so
`.venv` is excluded only through `.gitignore`. Outside a git checkout, Ruff
lints site-packages: an export without `git init` reported 2,418 files to
reformat. Both CI recipes check out with `git init` and a fetch, so this is a
shared fragility, not a difference.

## Real runs (CG `b9f48d1d`, each recipe in its own `git init` export)

| Run | Recipe | Clean tree | Probe |
|---|---|---|---|
| R-A | native: uv 0.13.8, `uv sync --locked --no-build --extra dev`, the two `uv run` commands | check exit 0, format exit 0, 2,725 files formatted | check exit 1, format exit 1 |
| R-B | org-ci: uv 0.12.1 first on PATH, `make repo-setup`, `make repo-check` | exit 0, "All checks passed!", 2,725 formatted | `make repo-check` exit 2 (Ruff's exit 1); `format --check` exit 1 |

The probe used the same files in both trees:
- `zz_l5probe/bad_lint.py`: F401 ×2, I001, UP045, E711, UP031, E501.
- `zz_l5probe/bad_format.py`: a format violation.
- `docs/zz_l5probe_excluded.py`: a violation in an excluded path.
- `dist/zz_l5probe_ignored.py`: a violation in a gitignored path.

Both recipes reported the same 7 findings; the diff of sorted
(file, code, row, column) sets is empty. Both flagged 1 file to reformat, and
both skipped the excluded and gitignored probes.

## Gaps

**G1 (guarantee): push to `main`.**
- The org ruleset does not instantiate org-ci on a native push to Cursor-Governance: there were 0 runs in 14 days. Core's own interface still lists this as UNKNOWN (`ruleset-instantiates-workflow-on-native-push`, `.l9/org-runtime-interface.yaml:200-212`); this data disproves it for Cursor-Governance.
- Of 335 landed `main` SHAs in the window, 122 never ran in the merge queue. All 122 are PR merges that bypassed the queue (each has an associated PR); none was a direct push. Examples: `013fbf6671af` (#1806), `5c7422949003` (#1708), `57fe8f774cec` (#1805).
- For those 122 SHAs, org-ci checked the PR merge ref at PR time, not the landed tree.
- Core's nightly full suite does run CG `make check` on the `main` tip daily (job 148220564714: `+ make check`, `ruff check .`, `ruff format --check .`). But it runs on the tip only, up to about 24 h late, and inside a nightly that is red every night on `make test`.

**G2 (timing): PRs into non-default bases.**
- Only the native run gives Ruff feedback on these PRs (1,485 native vs 1,335 org-ci PR runs).
- Their content still reaches `main` through a default-base PR or the queue, where org-ci runs. This is not a coverage gap.

## Proposal (not built; awaiting CTO approval)

**No Core config absorption closes G1.** It is an event gap. No Core config
value makes org-ci run on a consumer push, and Core has no trigger of its own
for consumer pushes.

**Smallest closure (not Core):** require the merge queue for every merge into
Cursor-Governance `main` (organization or CG ruleset). Then:
- every landed `main` SHA is a merge_group SHA that org-ci already checked on that exact revision;
- G1 closes, and Core becomes a superset for Ruff content;
- G2 remains timing-only.

At that point the CG retirement below becomes routable.

**Core-side alternative:** the Core-owned default-branch dispatcher that the
interface names as the remedy would need a push trigger Core does not have,
without a new App or consumer workflow. It is out of scope for this lane.

## CG retirement text (HELD — routable only after G1 closes; CG is under operator PAUSE; do not edit CG)

> **Lane: CG-RUFF-RETIRE (F-003).**
> - **Precondition:** every merge into Cursor-Governance `main` goes through the merge queue (ruleset), verified on 14 days of run data with 0 landed `main` SHAs outside merge_group.
> - **Change:** in `.github/workflows/l9-lint-test.yml` job `lint`, delete only the two steps `ruff check` (`:99-100`) and `ruff format --check` (`:101-102`).
> - **Keep:** the job and its required context `Lint and Type Check`, and the steps "Install lint tools", "Controller manifest guard", mypy (advisory), `uv lock --check` and the conflict-marker scan.
> - **Do not touch:** `Repo.mk`, `ops/make/quality.mk` or `pyproject.toml`. Ruff ownership moves to Core's `{required_check}` via `make check`.
> - **Evidence:** `docs/campaigns/ccvc/L5-RUFF-OWNER.md` in l9-ci-core.
> - **Acceptance:** a PR and a merge_group run in which `{required_check}` runs `ruff check .` and `ruff format --check .`, and no `l9-lint-test.yml` step runs Ruff.

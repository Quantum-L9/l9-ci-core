# PIN-2 — Core references its own actions by `$/` (operator decision M14)

**State: built (BUILD-PIN-2) on the auditor's tests-first PR #403, including
the master's extension (every Core workflow, the one-PR kill switch, the
nightly Core revision).** Law: `AGENTS.md` §58, which amends §8 and §16.

## What changes

- Every Core action reference in Core's own workflows is
  `uses: $/.github/actions/<name>`, resolving at the workflow's own running
  commit: `org-ci.yml`, `central-semgrep.yml` (and `nightly-sink.yml`, rendered
  from it), `analyze-semgrep.yml`, `normalize-semgrep-report.yml`,
  `publish-analysis.yml`, `publish-sarif.yml`, `profile-normalize-semgrep.yml`.
  Only the promotion canary's rendered legs still carry Core SHA pins.
  `profile-normalize-semgrep.yml` keeps its one reusable-workflow pin
  (`normalize-semgrep-report.yml@a715fac6`).
- Kill switch (one pull request): `tools/render_sdk_pins.py` also renders
  `analyze-semgrep.yml`'s `sdk-revision` fallback, so setting the manifest
  default to an admitted revision and rendering moves every workflow fallback
  and the provision default; `provision-sdk` and `invoke-sdk` run by `$/` from
  that same commit, so no pin advance follows.
- Nightly evidence: `build-artifact-manifest` takes a required `core-revision`
  (`github.workflow_sha`) and records it in the index as an optional top-level
  `core` object beside `sdk`; a non-SHA value fails. `retrieve-artifacts`
  accepts and checks that key; `.l9/artifact-protocol.yaml` lists the binding.
- One rule in four checks (sha-pins in `org-ci.yml`,
  `tools/check_workflow_integrity.py`, `validate_release.py`,
  `tests/architecture/test_external_action_pins.py`): `$/.github/actions/<x>`
  passes; `$/` with `@<ref>`, outside `.github/actions/`, with `..`, or inside
  an action definition fails; unpinned and floating references still fail.
- `tools/advance_core_action_pins.py` has no default target (it refuses with a
  reason); `tools/check_core_pin_ancestry.py` guards
  `profile-normalize-semgrep.yml` only. `tools/promotion_canary.py` watches the
  actions `org-ci.yml` calls through `$/` and finds its `$/` provision-sdk step.

## Acceptance

| Item | Status | What settles it |
|---|---|---|
| (a) A consumer ruleset run with a `$/` step resolves the action at Core's `github.workflow_sha` | NOT_RUN | The first consumer ruleset run of the required workflow after this merges: its `$/` steps run from Core at the logged `CORE_SHA` (expense-judge step) |
| (b) `merge_group`: `github.workflow_sha` / `CORE_SHA` | NOT_RUN (UNKNOWN) | The first consumer merge_group run after this merges logs `CORE_SHA` in the expense-judge step; no merge_group run in scope logs it today |
| (c) A non-Core `owner/repo` reference without a 40-hex SHA still fails every check | covered by tests | `tests/workflows/test_org_ci_hygiene_checks.py`, `tests/tools/test_check_workflow_integrity.py`, `tests/release/test_validate_release_action.py`, `tests/architecture/test_external_action_pins.py` |
| (d) `$/x@<ref>` is refused | covered by tests | the same four modules |

`pull_request` is observed: Cursor-Governance runs 46733443332 and 46733820158
logged `CORE_SHA: cf7b7eb…`, Core `main`'s head at run time. The `$/` form ran
green in Core on spike #399 (run 46735588861), inside Core only.

### Trigger context, one line per converted workflow

- `org-ci.yml` — NOT_RUN: trigger context of a consumer ruleset run (pull_request, merge_group) and the Core default-branch push call; `$/` resolves at Core `main`'s head.
- `central-semgrep.yml` — NOT_RUN: trigger context of its callers' runs, where `$/` resolves at the commit its caller runs it from.
- `nightly-sink.yml` — NOT_RUN: trigger context of the scheduled Core run; `$/` resolves at Core `main`'s head, recorded as `core-revision`.
- `analyze-semgrep.yml` — NOT_RUN: trigger context of Core's self-analysis call; `$/` resolves at that commit.
- `normalize-semgrep-report.yml` — NOT_RUN: trigger context of a call from `profile-normalize-semgrep.yml` at its pinned SHA; `$/` resolves at that SHA.
- `publish-analysis.yml` — NOT_RUN: trigger context of Core's self-analysis publication call.
- `publish-sarif.yml` — NOT_RUN: trigger context of its publication call.
- `profile-normalize-semgrep.yml` — NOT_RUN: trigger context of its dispatch or call.

## Open (CTO)

- actionlint 1.7.12 reports every `$/` reference as "ref is missing"; the
  acceptance test limits that ignore to `org-ci.yml`, so the other converted
  workflows and the rendered ones are flagged by the org `actionlint` check.
- The canary's head legs carry `$/` (the pull request's own commit, which no
  render can name as a SHA); the acceptance allowlist expects every leg,
  head legs included, to keep Core SHA pins.

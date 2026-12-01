# PIN-2 — Core references its own actions by `$/` (operator decision M14)

**State: built (BUILD-PIN-2) on the auditor's tests-first PR (TESTS-PIN-2,
#403).** Law: `AGENTS.md` §58, which amends §8 and §16.

## What changes

- `org-ci.yml`: the five Core action steps (`install-biome`,
  `check-toolchain-alignment`, `resolve-consumer-metadata`,
  `resolve-governance`, `run-repository-verification`) use
  `uses: $/.github/actions/<name>`, which resolves at the workflow's own
  running commit. No Core action SHA pin is left in `org-ci.yml`.
- sha-pins (`org-ci.yml`), `tools/check_workflow_integrity.py`,
  `.github/actions/validate-release/validate_release.py` and
  `tests/architecture/test_external_action_pins.py`: `$/x` passes; `$/x@<ref>`
  and `$/` inside an action definition fail; unpinned and floating references
  still fail.
- `.github/actionlint.yaml`: actionlint 1.7.12 reports `$/` as "ref is
  missing"; that one message is ignored for `org-ci.yml` only.
- `tools/advance_core_action_pins.py` targets `DEFAULT_WORKFLOWS`
  (`central-semgrep.yml`); `tools/check_core_pin_ancestry.py` guards
  `analyze-semgrep.yml`, `publish-analysis.yml`, `publish-sarif.yml` and
  `normalize-semgrep-report.yml`. Neither covers `org-ci.yml` any more.
- `tools/promotion_canary.py` watches the actions `org-ci.yml` calls through
  `$/`, so a change to one still runs the canary.

## Acceptance

| Item | Status | What settles it |
|---|---|---|
| (a) A consumer ruleset run with a `$/` step resolves the action at Core's `github.workflow_sha` | NOT_RUN | The first consumer ruleset run of `org-ci.yml` after this merges: its `$/` steps run from Core at the logged `CORE_SHA` (expense-judge step) |
| (b) `merge_group`: `github.workflow_sha` / `CORE_SHA` | NOT_RUN (UNKNOWN) | The first consumer merge_group run after this merges logs `CORE_SHA` in the expense-judge step; no merge_group run in scope logs it today |
| (c) A non-Core `owner/repo` reference without a 40-hex SHA still fails sha-pins, the integrity checker and the release validator | covered by tests | `tests/workflows/test_org_ci_hygiene_checks.py`, `tests/tools/test_check_workflow_integrity.py`, `tests/release/test_validate_release_action.py`, `tests/architecture/test_external_action_pins.py` |
| (d) `$/x@<ref>` is refused | covered by tests | the same four modules |

`pull_request` is observed: Cursor-Governance runs 46733443332 and 46733820158
logged `CORE_SHA: cf7b7eb…`, Core `main`'s head at run time, so `$/` there
resolves at Core `main`. The `$/` form itself ran green in Core on spike #399
(run 46735588861), inside Core only.

## Open (CTO)

- The two workflows rendered from `org-ci.yml` (`nightly-sink.yml`,
  `promotion-canary.yml`) inherit its `$/` lines, which actionlint 1.7.12
  flags; the ignore is limited to `org-ci.yml` by the acceptance tests.
- After this merges, the canary's base leg (rendered from `main`) carries `$/`
  and would resolve at the pull request's own commit; the base leg needs a
  rewrite of `$/` to the base tip's SHA to keep the differential verdict.

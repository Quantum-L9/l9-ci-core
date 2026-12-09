# R-457 — `retired()` retires nothing without authoritative lifecycle evidence

Campaign `ci-core-pec-2026-12`, lane R-457. The finding is #457: the nightly
sink's `retired()` closed code-scanning alerts on **negative** evidence — a
category with open alerts and no SARIF file tonight — treating "no file
tonight" as proof the scanner instance was removed. "No file tonight" is not
removal evidence: a failed, skipped, unavailable or unknown run also produces
no file, and retiring it closes real alerts. That is a false closure.

The change is commit `9c16ad9bbaa8b8a2812e5fba8e3ec14ee81815fc` on branch
`pec/w0/task-002` (parent `94f715e`, an ancestor of `main`). It is not merged:
`main` tip is `bf2e85c`. Files changed: `tools/nightly_sink.py`,
`tests/tools/test_nightly_sink.py`.

## Which lifecycle source `retired()` now trusts

`retired()` now trusts exactly one source of removal evidence: its `intended`
parameter — the authoritative, per-repository inventory of `l9-central`
scanner-instance names that should run for the repository. It is a
`Set[str] | None`. The retirement rule is now positive and three-way:

- a category that published SARIF tonight (`files`) is alive and never retired;
- a category named in `intended` is intended to run, so an open alert with no
  SARIF tonight is a failed/skipped/unavailable/unknown run — never removal
  evidence — and its alerts stay open;
- only a category that is neither published nor intended is intentionally
  removed, and only it is retired.

The previous rule was `set(tools) - set(files)` — "open alerts minus tonight's
files" — which trusted the absence of a file as removal evidence.

**No such lifecycle source exists in Core.** `_cmd_publish` calls
`retired(alerts, files)` with no `intended`, so it is `None`. The function
treats `None` and `set()` identically (L9-UNKNOWN-001): an empty inventory
names no removal and is unknown evidence, so it returns `{}` and **retires
nothing** at runtime. The previous behaviour — uploading empty analyses that
closed alerts — is disabled, not merely narrowed, until an authoritative
inventory is provided.

## The smallest authoritative source Core would need

Because none exists, the smallest authoritative source Core would need is a
per-repository, Core-owned set of the `l9-central` instance names that should
run for that repository — exactly the `Set[str]` shape `intended` already
accepts, and nothing more. A name in the set means "should run, never retire";
a name absent from the set and from tonight's files means "intentionally
removed, retire". No per-instance metadata, timing or reason is required for
retirement itself.

The smallest concrete form is a Core-owned data file keyed by repository
(analogous to the §39 supply-chain exemptions under
`.github/actions/run-supply-chain/repositories/<owner>__<name>.json`, or §17's
`contract-policy.json` projection), whose value per repository is that set of
instance names. The `publish` command would then resolve the set for
`$GITHUB_REPOSITORY` and pass it as `intended`. Nothing in the consumer would
select content, matching §3 (Core owns governance, not the consumer).

## Every existing test changed, and why

Nine existing tests changed; each change is the same in kind — the test's
`retired(...)` call now passes an explicit `intended=` inventory. The reason is
uniform: `retired()` now requires positive lifecycle evidence before it retires
anything, and the old calls `retired(alerts, files)` would now return `{}`
(retire nothing). Each test therefore supplies the inventory that authorizes
the removal it asserts, so the retirement path it pins is still exercised.

| Test | Change | Why |
|---|---|---|
| `PublishTests.test_an_empty_retirement_run_never_takes_codeqls_driver` | `intended={"python"}` | Authorizes the `typescript` removal so the empty-run driver is still asserted. |
| `RetireTests.test_a_category_with_open_alerts_and_no_file_tonight_gets_an_empty_run` | `intended=set(self.tonight())` | Tonight's `python` is the only intended instance; `typescript`/`consumer-x` are still retired. |
| `RetireTests.test_a_live_category_without_the_trailing_slash_is_retired` | `intended=set(self.tonight())` | Keeps `python` intended so the live-shaped `typescript` and `consumer-x` still retire. |
| `RetireTests.test_the_old_filter_would_have_retired_nothing_on_live_data` | `intended={"python"}` | Asserts `retired()` still yields `typescript` under the new positive rule. |
| `RetireTests.test_only_l9_central_categories_are_ever_retired` | `intended={"python"}` | Same: authorizes the `rust` removal while the `/language:` and `codeql-*` guards hold. |
| `RetireTests.test_a_retired_category_keeps_the_tool_that_raised_its_alerts` | `intended=set(tonight)` | The added `actionlint` file is intended; `biome`/`typescript`/`gitleaks` still retire under their own tools. |
| `RetireTests.test_a_category_whose_tool_cannot_be_told_is_left_open` | `intended={"python"}` | Authorizes the `rust` removal; the no-tool/two-tool categories stay open as before. |
| `RetireTests.test_nothing_to_retire_when_every_category_is_published` | `intended={"python"}` | Documents that "nothing to retire" now also names `python` as intended. |
| `AuditCodeqlCategoriesAreNeverRetiredTests.test_the_sinks_own_codeql_category_is_never_retired` | `intended={"python"}` | Keeps the codeql-* protection asserted while `rust` still retires. |

No pre-existing test was weakened: every assertion still runs against the
retirement path, now with the positive-evidence precondition made explicit.

## False-closure census

The census of past false closures — which repositories, categories and alert
numbers the old `retired()` wrongly closed before this fix — is collected
separately from live code-scanning data, by a remote read that is outside this
campaign's writable scope. That census is UNKNOWN here; this report does not
state it and does not guess it.

## Audit finding

- **Finding #457.** `tools/nightly_sink.py` `retired()` closed code-scanning
  alerts on negative evidence (open alerts with no SARIF file tonight),
  treating a failed, skipped, unavailable or unknown run as removal. It
  uploaded empty analyses that code scanning used to close real alerts — false
  closures.
- **The fix.** `retired()` gains an `intended: Set[str] | None` authoritative
  inventory; it retires only a category that is neither published nor
  intended, and `None`/`set()` (L9-UNKNOWN-001) retires nothing.
  `_cmd_publish` calls `retired(alerts, files)` with no inventory, so the sink
  retires nothing at runtime and prints one `NOT_RETIRED` line per preserved
  category. `_open_categories` was factored out so the preserved set can be
  computed for that report.
- **Failing-first tests that pin it** (`tests/tools/test_nightly_sink.py`),
  each failing on the pre-fix `retired()` and passing on the fix:
  - `RetireTests.test_an_empty_inventory_retires_nothing` — `None` and `set()`
    both retire nothing (L9-UNKNOWN-001);
  - `RetireTests.test_a_non_empty_inventory_retires_only_the_removed_instance` —
    only the removed instance retires; an intended scanner with no SARIF stays
    open;
  - `RetireTests.test_an_intended_scanner_without_sarif_tonight_is_not_retired` —
    semgrep, bandit, actionlint and biome are never retired while intended;
  - `RetireTests.test_a_failed_skipped_unavailable_or_unknown_run_preserves_findings` —
    no-file tonight is never removal evidence;
  - `L5aPublishCommandTests.test_publish_emits_not_retired_per_preserved_category` —
    the publish command emits `NOT_RETIRED` and uploads no empty analysis.

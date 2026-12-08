# SINK-RETIRE-Q1 — `retired()` and its lifecycle source

This report answers one question: which lifecycle source `retired()`
(`tools/nightly_sink.py`) now trusts when it decides whether to retire a
code-scanning category, and what Core would need to change that answer.

## 1. Which lifecycle source `retired()` now trusts

**None exists; `retired()` retires nothing.**

`retired()` (`tools/nightly_sink.py:387`) has one authority input: its
`intended` parameter, an "authoritative intended-scanner inventory that
positively names the scanners still publishing for this repository"
(`tools/nightly_sink.py:398-400`). Retirement is only performed for a gone
category — one with open alerts and no SARIF file tonight — that `intended`
does not name.

No such inventory exists for every category the sink publishes. The docstring
records the candidates that were checked and found insufficient
(`tools/nightly_sink.py:403-407`):

- the required-instances plan names **Semgrep instances only**
  (`language:python`, `language:typescript`, `consumer:*` —
  `.github/actions/plan-required-instances/executable-targets.json`);
- the plan matrix, the `.l9` contracts, and the rendered workflow inputs name
  **none**.

Because no authoritative inventory exists, the publish caller
(`_cmd_publish`, `tools/nightly_sink.py:2394`) passes no `intended`, which
defaults to `None`. `retired()` then takes the early return
`return {}, gone` (`tools/nightly_sink.py:426`): it retires nothing, and each
gone category is returned as *preserved* and reported as one `NOT_RETIRED`
line ("no authoritative lifecycle evidence the scanner instance was removed —
no SARIF tonight", `tools/nightly_sink.py:2400`).

The phrase "lifecycle source" in this campaign means that authority: the
source of "authoritative lifecycle evidence" that a scanner instance was
actually removed. Today there is none, so a missing SARIF file is never, by
itself, treated as removal.

## 2. The smallest authoritative source Core would need

If none exists — which is the present state — the smallest authoritative
source Core would need is a **single per-repository intended-scanner
inventory**: a set that positively names every scanner instance still
publishing for that repository, in the sink's `l9-central/<name>` category
spelling. Only a gone category the inventory does not name may be retired.

Minimum content, per repository:

- every **Semgrep instance** — `language:python`, `language:typescript`, and
  each declared `consumer:<pack>` — already named by the required-instances
  plan (`executable-targets.json`); and
- the six **single-tool categories** `biome`, `bandit`, `gitleaks`,
  `no-bytecode`, `sha-pins`, `actionlint` (`SINGLE_TOOL_CATEGORIES`,
  `tools/nightly_sink.py:75-77`), which nothing names today.

The `codeql-*` categories need no entry: they are never retired
(`tools/nightly_sink.py:421-423`), because their upload is skipped while
CodeQL default setup is enabled, so "no file tonight" does not mean the
instance is gone.

In short, the smallest *new* authority is an inventory that adds the six
single-tool categories to what the required-instances plan already names for
Semgrep. Semgrep instances alone are insufficient, which is exactly why the
docstring says the required-instances plan "names Semgrep instances only".

## 3. Every existing test changed, and why

The change under report (commit `e0296f9`, "pec: test_nightly_sink output")
flipped `retired()`'s contract from "retire every gone category by default" to
"retire nothing without positive lifecycle evidence", and changed its return
value from a single `retire` dict to the pair `(retire, preserved)`. Every
pre-existing test that pinned the old contract was changed for that reason —
to assert `retire == {}` and the new `preserved` list.

Changed existing tests in `tests/tools/test_nightly_sink.py`:

- `test_an_empty_retirement_run_never_takes_codeqls_driver` →
  `test_a_missing_category_is_preserved_and_never_takes_codeqls_driver` —
  no retirement without evidence, so the category is preserved instead of
  being closed under a wrong driver.
- `test_a_category_with_open_alerts_and_no_file_tonight_gets_an_empty_run` →
  `test_a_category_with_open_alerts_and_no_file_tonight_is_preserved` — a
  missing file tonight is no longer evidence of removal.
- `test_a_live_category_without_the_trailing_slash_is_retired` →
  `test_a_live_category_without_the_trailing_slash_is_preserved` — both
  category spellings now name a *preserved* instance, never a retired one.
- `test_the_old_filter_would_have_retired_nothing_on_live_data` — assertion
  updated to the pair `({}, ["typescript"])`: the pre-fix filter's
  slash-terminated spelling is now the reason the category is preserved, not
  retired.
- `test_only_l9_central_categories_are_ever_retired` →
  `test_only_l9_central_categories_are_ever_preserved` — the scope rule now
  bounds what is *preserved*, since nothing is retired.
- `test_a_retired_category_keeps_the_tool_that_raised_its_alerts` →
  `test_a_removed_instance_keeps_the_tool_that_raised_its_alerts` — now passes
  `intended=set()` so a positively-removed instance is still retired under its
  own tool driver; the "retired" wording only makes sense with an inventory.
- `test_a_category_whose_tool_cannot_be_told_is_left_open` — now passes
  `intended=set()` and asserts the preserved list `["mixed", "nameless"]` in
  addition to the retired `rust` instance.
- `test_nothing_to_retire_when_every_category_is_published` →
  `test_nothing_to_preserve_when_every_category_is_published` — the empty
  case now expects the pair `({}, [])`.
- `AuditCodeqlCategoriesAreNeverRetiredTests.test_the_sinks_own_codeql_category_is_never_retired`
  — rewritten to the preserved semantics: `codeql-python` stays out of the
  preserved list, and `rust` is preserved rather than retired.

New tests added by the same change (not "changed existing" tests, listed for
completeness):

- `test_an_open_semgrep_instance_with_no_sarif_tonight_is_not_retired`
- `test_an_open_bandit_category_with_no_sarif_tonight_is_not_retired`
- `test_an_open_actionlint_category_with_no_sarif_tonight_is_not_retired`
- `test_an_open_biome_category_with_no_sarif_tonight_is_not_retired`
- `test_a_failed_skipped_unavailable_or_unknown_run_preserves_its_findings`
- `test_an_intentionally_removed_instance_is_retired_when_an_inventory_names_the_rest`
- `NotRetiredEmissionTests.test_publish_emits_one_not_retired_line_per_preserved_category`

Together they pin the negative witnesses (a failed, skipped, unavailable or
unknown run preserves its findings) and the one positive path (with an
inventory naming the rest, a genuinely removed instance is retired).

## False-closure census

A **false closure** is the failure mode this change removed: `retired()`
uploading an empty analysis that closes an alert whose scanner never
re-scanned it, because a missing SARIF was mistaken for an intentionally
removed instance.

The **census of past false closures** — which alerts were closed that way on
past nights — is collected separately from live code-scanning data. It is a
remote read against code-scanning history, performed outside this campaign.
Its value is **UNKNOWN** here.

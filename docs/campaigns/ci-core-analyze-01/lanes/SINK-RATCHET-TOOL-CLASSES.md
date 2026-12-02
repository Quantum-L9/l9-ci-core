# Lane SINK-RATCHET-TOOL-CLASSES + SINK-CODEQL-DEFAULT-SETUP

Campaign: ci-core-analyze-01. Assigned by the CTO on 2026-12-02. The master
ruled that both changes ship in one sink PR, because both touch
`tools/nightly_sink.py`. This spec is committed in the same PR (SPEC-IN-PR).

## Evidence

Nightly-sink run
[46845785547](https://github.com/Quantum-L9/l9-ci-core/actions/runs/46845785547)
ran on 2026-12-02 at Core `4b2fc895`. The sink has failed on 5 consecutive
nights.

| Job | Repository | Failure |
|---|---|---|
| 143337656916 | Cursor-Governance | "ratchet failed: a tool's open count rose": 35 → 1246 |
| 143337656869 | Enrichment.Inference.Engine | "ratchet failed: a tool's open count rose": 11 → 60 |
| 143337656721 | l9-ci-core | CodeQL upload refused: "CodeQL analyses from advanced configurations cannot be processed when the default setup is enabled" |
| 143337656793 | l9-ci-sdk | the same refusal |

CG's verdict shows the counts. It had 1212 new alerts, 1 fixed and 1246 open,
with `advisory: 0`, although the bandit step reported "1168 finding(s)". EIE
had 56 new, 7 fixed and 60 open, also with `advisory: 0`, although bandit
reported 25 findings. In both repositories every category was uploaded, and
CodeQL was accepted (`retired: []`).

## Root causes

1. **Advisory tools were counted.** `ADVISORY_CATEGORIES` already lists
   `bandit` and `biome`. `advisory_alerts` compared each alert's category with
   the uploaded spelling `l9-central/<name>/`.
   - GitHub stores as the category "everything in the string until the last
     forward slash". Its docs give `my-analysis/tool1/` as an example, which
     becomes category `my-analysis/tool1`. Source:
     <https://docs.github.com/en/code-security/code-scanning/integrating-with-code-scanning/sarif-support-for-code-scanning>,
     the `runAutomationDetails` section.
   - Alerts therefore read back as `l9-central/bandit`, which never matched,
     so every bandit and Biome alert counted as blocking.
2. **The first night was judged per repository, not per tool.** `judge` used
   `previous is None` for the first night, so a category that appeared for the
   first time on a repository that already had a baseline counted as a rise.
3. **The headline counted every tool as "Semgrep, open".**
4. **CodeQL default setup refuses this sink's CodeQL upload.** The publish then
   fails red every night until the owner changes the setting.

## Change (`tools/nightly_sink.py` only; the workflow is unchanged)

### 1. Advisory tools, from one declared source

- `ADVISORY_CATEGORIES` (`biome`, `bandit`) stays the only list.
- `category_name()` reads either spelling, `l9-central/<name>/` or
  `l9-central/<name>`, as the same instance.
- `advisory_alerts` compares by instance name.
- A test checks that the workflow agrees with the list in both directions:
  every step in `nightly-sink.yml` labelled "advisory" names a tool in the
  list, and every tool in the list has such a step.
- On the issue, advisory alerts are counted apart and labelled per tool, for
  example `Advisory tools (reported, never counted): 1168 (bandit 1168)`.
  They never enter the ratchet.

### 2. Per-category baselines

The snapshot gains `categories: {<instance>: [accepted alert numbers]}`. The
schema stays `l9.nightly-findings-snapshot/v1`, with the key added, and the
flat `alerts` list is kept. The snapshot regex now accepts the nested object on
its single line.

| Tonight's counted category | Verdict |
|---|---|
| In the previous snapshot's `categories` | Fails when its count rises, exactly as the whole-repository count did. On a failure, that category keeps its last accepted list as the bar. |
| Not in it, and its tool is not Semgrep | **baseline set `<name>`**: tonight's alerts are recorded and not judged. The issue line reads `baseline set <name>: N open, the first night for this tool (recorded, not judged)`. |
| A Semgrep instance not in it | Held with 0 alerts. Semgrep ran on every night a snapshot exists for, so its first alert is a rise, never a first night. |
| Uploaded tonight with no alerts | Recorded with an empty list, so the tool's first alert on a later night is a rise. |

- The uploaded categories are the keys of the publish step's per-category
  count file.
- The repository's own first night (no snapshot) still sets the whole baseline,
  and every category is recorded.
- **Migration from a snapshot without `categories`** happens once per
  repository.
  - The categories of the old snapshot's alerts are taken from the open alerts.
  - An alert fixed since then is read back by number. If that read fails, the
    night fails closed.
  - The old snapshot's alerts in advisory categories are removed from the
    bar. Before the fix they were counted as blocking, and leaving them in
    would hide a blocking rise. For example, 5 Semgrep plus 5 bandit alerts
    accepted, then 8 Semgrep alerts tonight, must still fail. This was found
    by the Codex review of #411.
  - The categories the old snapshot held, plus every Semgrep category, are
    judged together against the remaining count, as before.
  - Any other category sets its baseline.
  - If the migration night still rises, the old snapshot stays the bar.
- **Malformed `categories`** (not an object, or not lists of integers) raises
  `SinkError` and the night fails.

### 3. Per-tool headline

The issue shows one count per tool, then the total:

- `Semgrep, open in code scanning` counts Semgrep instances only (languages and
  consumer packs).
- Then `CodeQL` (`codeql-*`), then each other tool by name (`gitleaks`,
  `no-bytecode`, `sha-pins`, `actionlint`).
- Then `All counted tools, open in code scanning: N (previous night M)`.

A tool's previous count is shown only when every judged category of that tool
has a per-category previous count. The ratchet comment names the risen
category, for example ``open CodeQL alerts in `codeql-python` rose from 1 to
2``.

### 4. CodeQL default setup

- Before publishing, `skip_default_setup_codeql` reads
  `GET /repos/<r>/code-scanning/default-setup`.
  - **Only on `state: configured`**, that repository's `codeql-*` files are left
    out of the upload. Every other category still uploads.
  - The publish step prints the line `NOT_RUN codeql-upload <repo>: CodeQL
    default setup is enabled; advanced-configuration uploads are rejected
    (owner setting) (<categories>)` and appends it to `$GITHUB_STEP_SUMMARY`.
  - The report step writes the same line on the repository's nightly issue.
  - A skipped CodeQL category is not retired: its alerts stay as they are.
- **Any other answer** fails closed: `not-configured`, an unknown state, a
  refusal, or an API error. Today's behaviour stands: the upload is attempted,
  and a refusal fails the publish red, by name.
- The REST page for this endpoint names token scopes but no GitHub App
  permission. If the sink's App cannot read it, nothing is skipped, and the
  night stays red exactly as today.

## Not changed (a finding, not fixed here)

`retired()` uses the same slash-terminated spelling (`category.endswith("/")`),
so on live data it retires nothing. Run 46845785547 printed `retired: []` for
every repository. Fixing it would make the sink upload empty analyses that
close alerts, which is a behaviour change outside this lane. It is raised to the
CTO.

## NIGHTLY-RETIRE-FIX (2026-12-02): the finding above, fixed

The CTO took the finding above as lane NIGHTLY-RETIRE-FIX.

- **The fix.** `retired()` now builds its set of gone categories from
  `category_name(alert["category"])`, for `l9-central/` categories only. Both
  spellings name one instance: the live `l9-central/<name>` and the upload
  form `l9-central/<name>/`. `files`, tonight's published instances, is
  subtracted as before. No other function changes.
- **The retired run's tool (Codex on #418).** Code scanning closes alerts
  only for the same tool and category. Before this lane, the empty run always
  took the driver of tonight's first non-CodeQL file, so a dropped `biome` or
  `gitleaks` category would have got an `actionlint` run and stayed open. Each
  alert record now keeps its own `tool` name. A retired category's empty run
  is named for that tool, with `informationUri` and `version` taken from
  tonight's file by the same tool when one ran; otherwise the run carries the
  name alone. A category whose tool cannot be told (no name, or two names) is
  left as it is, so its alerts stay open rather than being closed under the
  wrong tool.
- **What the first nightly after merge closes.** For each repository, every
  open alert in an `l9-central/<name>` category for which no SARIF is
  published that night gets an empty analysis under that night's tool driver.
  Code scanning then closes those alerts, and the sink issue reports them as
  Fixed. These are instances a repository has dropped (a secondary language or
  a consumer rulepack) whose alerts have stayed open since the old filter
  stopped matching. Run 46845785547 printed `retired: []` for every
  repository.
- **Which categories that is, per repository: UNKNOWN from the building
  session.** Code scanning alerts and analyses answer HTTP 403 there, and the
  sink issues list alerts without their categories. The first nightly's log
  prints the `retired:` list, and its issue lists the closed alerts.
- **Nothing open on a live instance is closed.** A category whose instance
  publishes SARIF that night is in `files` and is subtracted, so it gets no
  empty analysis. Its alerts stay exactly as the night's real analysis leaves
  them. Categories outside `l9-central/` (CodeQL default setup, `codeql-*`)
  are never retired. Neither are the sink's own `l9-central/codeql-*`
  categories (audit of #418). Their upload is skipped while CodeQL default
  setup is enabled, so a missing file tonight does not mean the instance is
  gone. `test_the_sinks_own_codeql_category_is_never_retired` pins this.

## Tests

The tests are in `tests/tools/test_nightly_sink.py`, class
`SinkRatchetToolClassTests`. Their fixtures use the category spelling that
live alerts carry, with no slash.

- **Point 1**:
  - bandit and Biome are advisory in either spelling;
  - `ADVISORY_CATEGORIES` matches the workflow's advisory steps;
  - advisory alerts are labelled and counted apart.
- **Point 2**:
  - a first-night tool reports "baseline set" and passes;
  - an established tool's rise fails, and only that category keeps its bar;
  - a clean uploaded tool is recorded, and its first alert is a rise;
  - a Semgrep instance never gets a first night.
- **Point 3**: the headline gives a count per tool and the total.
- **Point 4**:
  - malformed categories fail closed;
  - a Semgrep rise from an old snapshot still fails;
  - the old snapshot's advisory alerts are not part of the bar;
  - an unreadable fixed alert fails the migration.
- **Replays of run 46845785547.**
  - The fixtures take their shape from the job logs: CG had 35 accepted, 34
    still open and 1 fixed, plus 1168 bandit and 44 CodeQL alerts; EIE had 11
    accepted, 4 still open and 7 fixed, plus 25 bandit and 31 CodeQL alerts.
  - The alert numbers and paths are synthetic, and no finding content is used.
  - Both replays pass with first-night notes. Before this change, both failed.
- **Default setup**:
  - `configured` skips only CodeQL and names the skip;
  - 404, 500, `not-configured` and an unknown state skip nothing;
  - the NOT_RUN line reaches the job summary and the issue.

Two existing tests had their expected values updated, because the contract they
pin changed on purpose:
- `test_a3_small_render_is_byte_identical`: the per-tool headline, the labelled
  advisory count, and `categories` in the snapshot.
- `test_a3_large_render_is_bounded_and_keeps_the_full_snapshot`: `categories`
  in the snapshot.

NIGHTLY-RETIRE-FIX tests (`RetireTests`). All three fail on the pre-fix code
and pass on the fix:
- `test_a_live_category_without_the_trailing_slash_is_retired`: a live-shaped
  `l9-central/typescript` category with no file tonight is retired, and the
  published `l9-central/python` is not.
- `test_the_old_filter_would_have_retired_nothing_on_live_data`: the pre-fix
  expression yields nothing on that category; `retired()` now yields it.
- `test_only_l9_central_categories_are_ever_retired`: `/language:python` and
  `codeql-python` are never retired.
- `test_a_retired_category_keeps_the_tool_that_raised_its_alerts`: `biome`,
  `typescript` and `gitleaks` are retired under Biome, Semgrep and gitleaks,
  never under tonight's first file (`actionlint`).
- `test_a_category_whose_tool_cannot_be_told_is_left_open`: no empty run is
  made for a category with two tools, or with none.
- `test_the_alert_record_keeps_its_tool`: the record reads `tool.name` from
  the alert.

## Blast radius and rollback

- **Scope**: Core's scheduled nightly sink only. No consumer PR check changes.
  `nightly-sink.yml` is unchanged (`nightly_sink.py render --check` is
  current).
- **Live on merge**: the next sink run migrates each repository's snapshot
  once.
- **Rollback**: `git revert <squash sha>`.
  - After the revert, the old snapshot regex (`\{[^}]*\}`) cannot read a
    per-category snapshot written in the meantime.
  - Each repository's first night after the revert therefore counts as its
    first night: the old code passes it and writes an old-format snapshot.
  - The ratchet then works as before from the next night.
  - The revert itself introduces no failure. It costs one unjudged night per
    repository.

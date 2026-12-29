# Scoped tests on pull requests: the shadow (2026-12-23)

Core runs no tests on a pull request; the nightly runs them all
([test-phase-nightly.md](test-phase-nightly.md)). The proposal is to run the few tests a
change is shown to reach. Founder decision 2026-12-23: **when that is unclear, the change's
tests are left to the nightly.**

This shadow measures that rule before anything is turned on. It runs no test, skips none and
changes no verdict or pull request. Turning scoped tests on is the Founder's decision, on
these numbers.

## What each nightly leg records

`tools/scope_shadow.py record` runs last in every full-suite leg that ran its suite. It
replays the repository's merges of the last 36 hours with Core's own selector
(`tools/pr_test_scope.py`) and writes `scope-shadow.json` (artifact
`l9-core-scope-shadow-*`, kept 90 days):

| Decision | Meaning |
|---|---|
| `run` | the selector named the tests, and they fit the 120 s budget |
| `untimed` | the selector named the tests, but no test phase was timed that night, so nothing says whether they fit |
| `none` | the change reaches no test |
| `nightly`, `unclear` | the selector could only answer with the whole suite |
| `nightly`, `over_budget` | the named tests are predicted to exceed 120 s |
| `error` | the selection could not be read |

- **Two readings of "clear"** are recorded: `relaxed`, and `relaxed_workflows`, which also
  follows a changed workflow to the tests that read it. **No consumer may use the second one
  today.** [pr-test-scope.md](pr-test-scope.md) keeps it for Core's own test jobs, because a
  consumer's workflow can decide which of its tests run: narrowing `pytest tests` to one file
  would count as a clear change. It is here so the Founder can see what allowing it would
  change, and the report marks it.
- **Merges of the window.** The branch's own line is fetched by depth until it reaches 36
  hours back. A line that ends earlier makes the night `partial`, and every merge of the
  window is replayed or counted in `not_replayed`.
- **Predicted seconds** are the night's test phase times the share of test files selected.
- **Failing test files** of the night come from the leg's own test phase, and only when it
  says how every collected test ended. A file that could not be imported, a stop before the
  end, or no session of that phase makes them unknown (`null`), never an empty list.
- **Which selector.** `core_revision` is the Core commit of the night, and `selector_sha256`
  the selector's own code.

## Reading several nights

Download the artifacts into one directory, then:

```bash
python3 -I tools/scope_shadow.py report <directory>
```

Each merge counts once. A test file that failed tonight and not the night before is judged
against the merges in between:

| Judgement | Meaning |
|---|---|
| run | one of them would have run it |
| left to the nightly | every merge that did not run it was unclear or over budget |
| possibly missed | one merge had a clear selection without the file, and another was unclear, untimed or not replayed: either may have broken it |
| missed | every merge had a clear selection, and none held the file |
| no merge | nothing was merged |
| merges not read | the history was missing or not replayed, so nobody can say |

**The misses are the numbers that matter:** a pull request would have looked tested and was
not. `missed` alone is a lower bound. A lock file, a workflow or a `conftest.py` changes on
most nights, and one such merge moves a miss to "possibly missed". So read the two together,
and look at each possible miss by its merges. `run` is an upper bound: it says one merge
would have run the file, not that this merge broke it.

The report also names every repository whose nights were selected by different versions of
the selector. Their numbers are added together; compare them only within one version.

## The test-order record (2026-12-29)

The same step also records, under `order`, what a cost-aware test order would have finished
inside the pull-request budget. It is record only and changes nothing:
[pr-test-scope.md](pr-test-scope.md), record 2026-12-29.

## Limits

- A new failure is not always a merge's fault: a clock, a service or a flaky test also counts.
- Merges past the newest 80, or not reached in four minutes, are counted as not replayed.
- A tool that does not finish records nothing and leaves the leg as it is. GitHub refusing the
  upload of the file does fail the leg, as for the leg's own receipt.
- Only pytest has a selector. Every merge of a vitest or node:test repository is `unclear`.
- l9-ci-core is not in this nightly, so it is not measured here.

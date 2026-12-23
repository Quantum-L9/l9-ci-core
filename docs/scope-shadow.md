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
| `none` | the change reaches no test |
| `nightly`, `unclear` | the selector could only answer with the whole suite |
| `nightly`, `over_budget` | the named tests are predicted to exceed 120 s |
| `error` | the selection could not be read |

- **Two readings of "clear"** are recorded: `relaxed`, and `relaxed_workflows`, which also
  follows a changed workflow to the tests that read it.
- **Predicted seconds** are the night's test phase times the share of test files selected.
- **Failing test files** of the night come from the leg's own test sessions.

## Reading several nights

Download the artifacts into one directory, then:

```bash
python3 -I tools/scope_shadow.py report <directory>
```

Each merge counts once. A test file that failed tonight and not the night before is judged
against the merges in between: `run` (one of them would have run it), left to the `nightly`,
`missed` (every merge had a clear selection, and none held the file), or `no_merge`.
**`missed` is the number that matters:** a pull request would have looked tested and was not.

## Limits

- A new failure is not always a merge's fault: a clock, a service or a flaky test also counts.
- Merges past the newest 80, or not reached in four minutes, are counted as not replayed.
- Only pytest has a selector. Every merge of a vitest or node:test repository is `unclear`.
- l9-ci-core is not in this nightly, so it is not measured here.

# Scoped tests and change classes: activation evidence (2026-12-24)

Campaign CI-SELECTIVE-ACTIVATION-01. Founder direction, 2026-12-24: selective test
execution and change classification operational in l9-ci-core, l9-ci-sdk,
l9-semantic-compiler-engine and Cursor-Governance, and in no other repository. It decides what `docs/scope-shadow.md` left
to the Founder, for these four.

## What a pull request runs

| Repository | Where | An unclear change |
|---|---|---|
| l9-ci-core | `self-ci.yml`, both test jobs | the whole lane |
| the other three | the test phase of Core's check | the bounded `test-fast` catalog; the whole suite is the nightly's (rule A) |

In those three, tests have 120 s, Core's existing ceiling. A run stopped there with no failure
is recorded as left to the nightly, never as a pass. One with a failure, or with no session
report, fails. A merge group, a push and the nightly run what they ran before.

**The other three are not operating yet.** The organization ruleset (21895545) has required
no workflow since 2026-12-21, so Core's check does not run on their pull requests. Only the
operator changes that ruleset (AGENTS.md §87).

## Would it have caught real failures?

Replay of the selector on past revisions whose tests failed, each at the merge commit CI
tested, against that commit's own base:

| Repository | Failing revisions | Whole suite or catalog | Every failing file selected | Missed |
|---|---|---|---|---|
| l9-ci-core, since 12-10 | 53 | 22 | 27 | 4, all `test_required_check_name.py`, now always run |
| l9-ci-sdk, since 11-10 | 22 | 11 | 8 | 3, one test that already failed on the base |
| l9-semantic-compiler-engine, since 11-13 | 34 | 13 | 21 | 0 |

**Two selector defects were fixed first.** Before that the compiler had two misses:

- A Make file that only lists tests selected the listed tests, not the tests that read the list.
- A test that loads a script by its path was not selected when a module that script imports
  changed.

## Time

- **Core** (measured module times over the last 40 merges): wall time falls by 69 s on average
  and 4 s at the median, and by over 60 s on 18 of the 40. A change to the workflows or to a
  shared tool still runs nearly everything.
- **The compiler and Cursor-Governance run no test on a pull request today.** Scoping adds up to
  120 s of tests there. It does not make them faster.

## Limits

- The replay uses recorded failures. A break nobody saw is not in it.
- A test that scans the whole tree is reached by no import or name. Core's known ones always
  run (`tools/render_test_modules.py` `ALWAYS`); in the others the nightly finds such a break.
- None of the four has a merge queue, so merge-group behaviour is proven by tests only.

## Change classes: all four in shadow, none on

`tools/pr_class_promotion.py` lets a repository leave `shadow` only on a receipt it can
re-evaluate: 10 clean documentation-only pull requests over 48 hours, with no mismatch. On
issue #421's snapshot of 2026-12-24T18:45:28Z it answers HOLD for all four, and no receipt was
written.

| Repository | Mode | Documentation-only merges | What holds it |
|---|---|---|---|
| l9-ci-core | shadow | 1 of 166 since 12-14 | such pull requests almost never occur |
| Cursor-Governance | shadow | 11 of 175 since 12-14 | Core's check does not run there |
| l9-ci-sdk | shadow, was off | 6 of 26 since 12-14 | the same |
| l9-semantic-compiler-engine | shadow, was off | 7 of 43 since 12-14 | the same |

- **Enrolled:** the SDK and the compiler, with every document a check reads declared as code
  (`.l9/pr-class-readers.json`), so evidence counts from the first run of Core's check there.
- **Two holes closed before any `on`.** `make check` formats Core's root Markdown, so `*.md`
  leaves Core's allowlist. The compiler's `make check` read Markdown under `docs/` until its
  `ruff.toml` excluded it.
- **What `on` is worth:** 20 to 35 s of the analyze job on a documentation-only pull request.
  CodeQL already skips a change that touches no analysed language (AGENTS.md §60).
- **For the Founder:** Core cannot meet the criterion in a useful time. Keeping it, or accepting
  other evidence, is a decision about the gate, which this campaign does not change.

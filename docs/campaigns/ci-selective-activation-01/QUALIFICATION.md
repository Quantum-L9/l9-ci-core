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

In those three, tests have 120 s, Core's existing ceiling. The receipt of a run stopped there with
no failure says the rest is the nightly's, and never passes as test evidence; the check itself is
green. A run with a failure, or with a pytest session that did not end cleanly, fails. A merge group, a push and the nightly run what they ran before.

**The other three are not operating yet.** The organization ruleset (21895545) has required
no workflow since 2026-12-21, so Core's check does not run on their pull requests. Only the
operator changes that ruleset (AGENTS.md §87). The runner also reads this policy at Core's own
action pin, so it takes effect there after the binding engine's next `core-self` advance.

> **2026-12-26 correction.** The paragraph above was true when written. Since
> 2026-12-25 05:05 UTC a second organization ruleset, 30479387, requires Core's
> workflow and check on the default branch of l9-ci-sdk,
> l9-semantic-compiler-engine and Cursor-Governance, so the policy operates in
> Cursor-Governance and the compiler. No pull request into l9-ci-sdk `main` has
> run since. Runs and what they show:
> `docs/campaigns/ci-operational-consumption-01/LEDGER.md`.

## Would it have caught real failures?

Replay of the selector on past revisions whose tests failed, each at the merge commit CI
tested, against that commit's own base:

| Repository | Failing revisions | Whole suite or catalog | Every failing file selected | Missed |
|---|---|---|---|---|
| l9-ci-core, since 12-10 | 53 | 24 | 25 | 4, all `test_required_check_name.py`, now always run |
| l9-ci-sdk, since 11-10 | 22 | 11 | 8 | 3, one test that already failed on the base |
| l9-semantic-compiler-engine, since 11-13 | 34 | 13 | 21 | 0 |
| Cursor-Governance, 12-14 to 12-23 | 47 | 14 | 21 | 12, none shown to be the change's |

The 12 in Cursor-Governance: five fail only in files its CI does not collect
(`environment/program-execution`). In the other seven the same tests also failed on unrelated
branches at the time, or timed out. That they are broken bases or flakes is inferred from this,
not proven for each.

**Selector defects fixed first.** The compiler had two misses in the replay (the first two below).
An independent review reproduced the others by changing Core's own files:

- A Make file that only lists tests selected the listed tests, not the tests that read the list.
- A test that loads a script by its path was not selected when a module that script imports
  changed.
- A test helper that loads or names a file did not count for the tests that import it.
- A changed Python file no test reaches was reported only when nothing else was selected.
- A Core test that lists the tree can judge a file it never names. Every module whose text lists
  files now runs on every pull request (77 of 225 with the other always-run ones).

## Time

- **Core** (measured module times over the last 40 merges): the slower test lane falls by 38 s on
  average and 3 s at the median, and by over 60 s on 17 of the 40, from 249 s. It cannot fall
  below 146 s, the always-run modules. A change to a workflow or a shared tool still runs nearly
  everything.
- **The compiler and Cursor-Governance run no test on a pull request today.** Scoping adds up to
  120 s of tests there. It does not make them faster.

## Limits

- A change that makes an affected test hang is stopped at 120 s and left to the nightly, so its
  pull request is green in those three repositories.
- The replay uses recorded failures. A break nobody saw is not in it.
- A test that scans the whole tree is reached by no import or name. Core's known ones always
  run (`tools/render_test_modules.py` `LISTS_FILES`); in the others the nightly finds such a break.
- None of the four has a merge queue, so merge-group behaviour is proven by tests only.

## Change classes: all four on (2026-12-25)

**The Founder lifted the count on 2026-12-25:** "lift this restriction: ... Promotion needs 10 clean
docs-only PRs". The 48 hours were lifted on 2026-12-20. `tools/shadow_mismatch.py` `EXIT_DOCS` and
`EXIT_HOURS` are 0. All else in the gate stands: fresh evidence, no recorded mismatch or unknown, the
kill switch, the rollback and the fail-closed fallback. Each repository has a receipt under
`.l9/pr-class-promotions/`, judged on issue #421's scan of 2026-12-25T00:51:07Z.

- **That evidence holds no documentation-only run**, so it proves no mismatch by absence only.
- **What was checked instead:** which documents a check reads. In Core, all 32 documents classed
  `docs` were replaced and `make validate`, `ruff check` and `ruff format --check` still passed. The
  SDK and the compiler were traced and their readers declared. In Cursor-Governance a static search
  found no check that reads the content of a document classed `docs`; that is weaker than a trace.
- **What a miss costs:** in the three repositories without their own test job on a documentation
  change, a test broken by a document is found by the nightly.
- **Undo:** `mode: shadow` for one repository, or the kill switch for all, on the next run.

The rest of this section is the record of 2026-12-24, before that decision.

## Change classes on 2026-12-24: all four in shadow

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

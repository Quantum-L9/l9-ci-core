# Lane DOC-CLASS — the CI-CLASS shadow mismatches (l9-ci-core #421)

Campaign `cg-drain-12-16`, decisions DR22/DR23. Master CTO session
`session_0144YsS2LFjbsxeV43XGghwv`. Assigned by CTO ASSIGN DOC-CLASS.

## Spec (from the ASSIGN)

- Read #421's evidence and reproduce its 26 mismatches from the recorded runs.
- Classify each one as a classifier defect, a missing path rule, or a change
  that is not docs but was expected to be. Fix the classifier at its root
  cause, with a regression test for each mismatch class.
- The exemption stays in shadow. Activating it is a separate decision, taken
  once the exit criterion passes.
- A mismatch where code would be wrongly exempted is a fail-closed priority.
- Run the targeted tests. The full suite is NOT RUN (gate).
- Non-goals: activating the exemption, changing workflow triggers, any other
  CI change.

## Evidence

#421 at scan `2026-12-17T06:45:59Z` (run 49994764327):

- Cursor-Governance: 26 mismatches, 1 unknown.
- l9-ci-core: 0 mismatches, 0 unknown.

All 26 mismatches are folded into the snapshot's aggregate, as counts only,
with no run ids. To reproduce them, I listed every failed
`.github/workflows/org-ci.yml` run in Cursor-Governance from 2026-12-02 to
2026-12-16 (273 runs) and read each run's `CI-CLASS` line. Exactly 26 were
`class=docs mode=shadow`: the counter's 26 (a docs-classed shadow run with a
failed job). Every one of their diffs is wholly under `docs/`.

| Class | Runs | Failure | Cause | Docs-caused? |
|---|---|---|---|---|
| A1. A formatter read a docs path | 47787711500, 48208925613 | `ruff format --check .` on Python code blocks in `docs/**/*.md` | Cursor-Governance's ruff did not exclude `docs/**` until `6d4cbf101` / `80a4c2dba` (2026-12-09 19:26 to 20:54) | yes, consumer config, since fixed |
| A2. A data file under docs | 48206228780 | Biome: `docs/.../handover/compiler-queue.json` not formatted | `docs/**` allowlisted JSON, which Biome formats (`biome.json` gained `!docs` in `6d4cbf101`) | **yes: classifier, fail-closed** |
| B. Red at base | 47156605166 | `test_refusal_commands_runnable` | Same failure on code-classed runs 47161376855 and 47158658055 at the same time | no |
| B. Red at base | 48707658645, 48708003479, 48923738087, 48924869894 | Test directories no required check collects | Same failure on code-classed runs 48705380204, 48926712444, 48926457004, 48926376603 | no |
| B. Red at base | 14 merge-group runs, 2026-12-13 02:23 to 06:47 (#1877, #2074) | `pytest-suites` timeout (124); hydration tests | Same timeout on code-classed runs 49078574624, 49073149152, 49070523337, 49067934713 | no |
| B. Red at base | 49613242805, 49615412799, 49618388677, 49619495557 (#2136) | `cannot import name 'command_init' from 'autonomy.cli'` | Two `autonomy` packages collide at base `6067eef5` (Cursor-Governance lane CG-AUTONOMY-COLLISION, MC-A274) | no |

The 1 unknown is 49956471068 (merge group, 2026-12-17). Its `analyze` reused
a passing receipt (`reused=true`, AGENTS.md §76, #655), so repository
verification was skipped and logged no `repository verification:` line. The
counter does not recognize that line.

## Root cause and fix (classifier)

`docs/**` granted docs to every file under `docs/`, including data, archives,
patches, source and scripts. In Cursor-Governance `docs/` that is 315 `.json`,
151 `.yaml`, 29 `.patch`, 20 `.py`, 10 `.zip`, 8 `.csv` and 2 `.sh` files.
Formatters, tools and tests read those files (A2). Under `on`, a lean docs run
would have skipped the checks that read them. That is code wrongly exempted.

Fix (`tools/pr_class.py` `DOC_FILE`, `path_class`): an allowlisted path is
docs only when it is a document a person reads, meaning prose (`.md`,
`.markdown`, `.rst`, `.txt`, `.adoc`) or an image (`.png`, `.jpg`, `.jpeg`,
`.gif`, `.webp`). Any other allowlisted path is `code`, with the reason
`not a documentation file type`. The suffix never grants docs: the allowlist
still has to match (spec item 3, "Allowlist, never an extension"). The rule
only narrows, so no path moves to a weaker class.

Class A1 is Markdown, which stays docs. Its cause was the consumer's
formatter configuration, which Cursor-Governance has since fixed, so no
classifier change applies to it.

Class B and the unknown are not classification errors. The full run failed
for a reason independent of the diff, or the counter misread a §76 skip.

## Replay (`pr_class._class_of_diff`, each merge against its first parent)

Cursor-Governance, last 183 merged PRs (#1601..#2181):

| Class | Main | This lane |
|---|---:|---:|
| docs | 39 | 23 |
| tests | 8 | 6 |
| pin | 2 | 2 |
| ci | 7 | 7 |
| code | 126 | 144 |
| unclassed | 1 | 1 |

18 PRs move up to `code`, and none move down:

- docs → code: #2176, #2158, #2156, #2137, #2130, #1877, #2074, #2051, #2001,
  #1961, #1974, #1945, #1947, #1956, #1913, #1848.
- tests → code: #1941, #1962.

Each moves because of a `.json`, `.yaml`, `.zip` or `.patch` under `docs/`.
l9-ci-core, last 92 merged PRs: no change.

## Not in this lane

The counter (`tools/shadow_mismatch.py`) still reports the 26 folded
mismatches and the 1 unknown. Folded records cannot be re-judged, and 23 of
the 26 are red at base. Bringing the count to zero needs one or more counter
changes, raised to the CTO as a question:

- (a) start the exit clock at the classifier-and-rules revision being
  measured, as spec §8 already says for a narrowed list;
- (b) stop counting a failure that is also red at base;
- (c) recognize a §76 reuse skip.

## Tests

- `tests/workflows/test_pr_class.py`: one regression test for each class this
  lane fixes (A2 data, non-documents, documents stay docs, mixed with data).
- Targeted: every suite that imports `pr_class`: 523 passed, 1 skipped (no
  `bandit` on PATH).
- Full suite: NOT RUN (gate).

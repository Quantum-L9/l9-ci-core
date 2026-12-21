# CI-RECEIPT-INTEGRITY — nightly receipt completeness is the verdict

Campaign CI-SELECTIVE-REUSE-01. Owner: master CTO session. Builder: swarm
child continuing CI-SELECTIVE-REUSE-01's coding lane.

Operator, overnight report: "Keep the existing CI-SELECTIVE-REUSE-01 coding
agent focused on making nightly receipt completeness authoritative and
restoring enforcement integrity", and "A faster green check with incomplete
evidence is not an improvement in assurance." Founder decision 2026-12-20:
each required context's conclusion must reflect valid verification evidence,
never unconditional success.

## Baseline (Core nightly full-suite run 50778413742, Core 1cac5af)

28 legs: 18 receipts `pass`; 9 `incomplete` while their jobs were green;
Quantum-Website-Cursor `fail` (no `.l9/repo-workflow.json`). Root causes:

| Group | Legs | Cause |
|---|---|---|
| A | l9-cognitive-runtime, SEO-Bot, Website-Bot, l9-meta-injector | no entry (so no `test_roots`) in Core's `.l9/pr-classes.json`: completeness `unknown` |
| B | SEO-Bot, l9-meta-injector (vitest 5.1.2), Website-Bot (`node --import tsx --test`) | the session capture sees only pytest and unittest: counts `unknown` |
| C | CEG 579, Gate 18, EIE 8, l9-graphiti-memory 24 | the consumer deliberately leaves tests out; the shortfall was reported, never declared or enforced |
| D | Cursor-Governance 726 | declared roots wider than the suite (see below) |
| E | all of the above | `nightly-full-suite.yml` judged the leg from exit codes only, so an incomplete receipt sat under a green job |

## Decisions (lane-local)

1. **Declared exclusions** (`test_exclusions: [{paths, why}]` per repository
   in Core's `.l9/pr-classes.json`, validated by `tools/pr_class.py`). The
   declaration is Core's, beside `test_roots`, so a run cannot narrow it.
   `tools/analyze_receipt.py` assigns each missing test to the first exclusion
   whose `paths` hold its file and records the accounting in the receipt's
   `expected-tests.json` attachment (`exclusions`, `undeclared_missing`),
   which the receipt binds by sha256. `completeness.reason` and the
   `collection_complete` detail name every declared exclusion and the
   undeclared count. The receipt still reads `incomplete`: an excluded test
   is declared, never counted as passed. Receipt schema v4 is unchanged.
2. **The receipt is the leg's verdict.** `analyze_receipt.py enforce DIR`
   accepts a leg only on: a `pass` receipt; a reused leg whose reuse key
   names its proving run (`reused_from` run id and receipt sha256); a leg
   whose repository declares no verification contract (`not_applicable`,
   unchanged warning); or an `incomplete` receipt whose only unmet obligation
   is `collection_complete`, from a full run that did not stop early, every
   missing test of which falls under a declared exclusion. Anything else
   fails. `nightly-full-suite.yml` runs it after the receipt is uploaded.
3. **core-self in a shallow checkout.** `binding-converge.yml` checks the
   consumer out at depth 1. `core_ref.self_candidate` fetched each pinned
   revision, but HEAD's own history stayed cut, so the forward-only ancestry
   check read every move as backward (BLOCKED). `complete_history` unshallows
   the checkout first. Tests: `tests/bindings/test_core_self.py`
   `ShallowCheckoutTests`, red before the fix (`'converged' != 'blocked'`).
4. **Template engine pin.** No change and no hand pin: the template's own
   binding `core-binding-engine` (class `core-ref`, which engine e5f21d7
   understands) already proposed l9-repo-template#149, e5f21d7 → eeb2579, in
   run 50746424703. The old engine skips the unknown `core-self` class per
   entry (exit 2 for Core's leg only). The next converging run settles #149.

## Exclusions declared, with evidence

| Repository | Paths | Cause (consumer source) | Runs elsewhere? |
|---|---|---|---|
| Cognitive.Engine.Graphs | `tests/integration/**`, `tests/performance/**`, `tests/unit/test_l9_org_pack_audit.py` | `Repo.mk` `repo-test` runs `pytest tests/ -m unit`; these are marked `integration`/`performance` and need Neo4j | **No CI job.** Only `make test-integration` via docker compose. Finding recorded. |
| Constellation.Gate | three `constellation-gate/tests/e2e/seam/` files | `tests/e2e/seam/conftest.py` deselects the CEG seam configuration this run does not exercise (`L9_SEAM_CONFIGURATION`) | Separate configuration runs (lane 4k) |
| Enrichment.Inference.Engine | `tests/e2e/**` | `tests/e2e/conftest.py` and `gate_loop/conftest.py` `collect_ignore_glob` unless opted in (`EIE_E2E=1`) | Opt-in rails only |
| l9-graphiti-memory | `tests/qualification/**` | `pytest.importorskip("graphiti_core")`; graphiti-core 0.30.2 is not installed | Live qualification only |
| Cursor-Governance | `**/_archived/**` (58), `docs/**` (47) | `pyproject.toml` `norecursedirs` | No; correctly out of scope |
| Cursor-Governance | `skills/*/scripts/*self_test.py` (54) | root `conftest.py` `collect_ignore`; the `skill-contracts` suite runs them as scripts with their own runners, which write no session line | Yes, nightly, unreported |
| Cursor-Governance | seven `environment/program-execution/` subtrees (523) | root `conftest.py:100` `collect_ignore` (program-execution eviction target, CANONICAL_LAW.md) | **No suite runs them** |

## Cursor-Governance gap (D)

`test_roots` stay as declared: every one of the 726 misses is a real
test-shaped file, so narrowing the roots would hide dead tests. Replayed
against run 50778413742 with the declarations above: **682 declared, 44
undeclared**, so the Cursor-Governance leg reads red until Cursor-Governance
fixes them (outside this lane):

- 38: `environment/agents/generated-data/tests/{instantiation,integration}/*`
  and `tests/test_ingest_memory_candidate.py`. The root suite `--ignore`s the
  directory and `run_wave3_tests.py` discovers only four subdirectories, so
  they run nowhere (`ops/config/pr-test-coverage-baseline.json:17-22` already
  lists them).
- 6: `program-execution-controller-template` `test_generator_reproducibility.py`
  and `test_declared_verify_checks.py` define test classes after
  `if __name__ == "__main__": unittest.main()`; run as scripts, those classes
  never exist.

## Non-pytest runners (B)

- `test_runner` (`pytest` default, `node-test`, `vitest`) in Core's
  `.l9/pr-classes.json`. A file-grained runner's tests are often generated at
  run time and are not Python, so its expected set is every file under its
  declared roots (`tools/expected_tests.py` `derive_files`), and a file is
  collected when any test from it ran (the session line's `runner`). Derived
  from the real trees: Website-Bot 230 files, SEO-Bot 157 (5 under the
  declared `tests/live/**` exclusion), l9-meta-injector 238.
- l9-cognitive-runtime runs pytest: its new `test_roots` entry is all it needs.
- Website-Bot (`node --import tsx --test`, Node 22): `l9_analyze_node_test.mjs`
  writes the same `l9.analyze-pytest-session/v2` session line, tagged
  `runner: node-test`. run.py attaches it through `NODE_OPTIONS` only for a
  repository declared `node-test`, and re-adds the default reporter first (tap
  off a TTY, spec on one), so the log is unchanged apart from durations
  (`RealNodeTests`). Node accepts both reporter flags in `NODE_OPTIONS`
  (`process.allowedNodeEnvironmentFlags`, Node 22.23.5). A run that names its
  own reporters is left alone. A test that runs the test runner adds no line.
- SEO-Bot, l9-meta-injector (vitest 5.1.2): vitest has no environment or
  `NODE_OPTIONS` path that adds a reporter (its defaults are hard-coded), so
  each consumer needs a one-line opt-in. Their declarations are in place; their
  receipts read counts unknown, and their legs red, until then. Raised as a
  CTO-QUESTION.

## Ruleset gap (BLOCKER for the operator)

Main-branch protection does not enforce any CI verdict on pull requests. Read
2026-12-21 (`gh api repos/Quantum-L9/l9-ci-core/rulesets/21895545`, "L9
canonical CI required", active): its `required_status_checks` rule lists **no
contexts** (`required_status_checks: []`, strict policy true), and there is no
required-workflow rule. So "Analyze (central Core)" no longer gates a merge
(l9-repo-template#149 reads `mergeable_state: clean` without it). Rulesets are
operator-owned; this lane changes none.

## Acceptance

- A Core nightly full-suite run after merge shows no leg green while its
  receipt reads incomplete, unless that receipt carries a declared
  disposition (`enforce`).
- l9-cognitive-runtime, SEO-Bot, Website-Bot and l9-meta-injector receipts
  report counts and expected tests (cognitive-runtime by roots; the JS legs
  by the runner work above).
- Cursor-Governance's gap is explained above, test by test group.
- `ShallowCheckoutTests` proves core-self evaluation in a depth-1 checkout.

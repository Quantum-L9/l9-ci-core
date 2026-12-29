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

> **2026-12-29 amendment.** The last row is withdrawn. Cursor-Governance's
> `program-execution-packages` and `program-execution-compiler` suites
> (`ops/config/python-contract.json`, 2026-12-23) run those seven subtrees every
> night: the receipt of nightly run 52499109446 collected all 523 of their
> expected tests and assigned none to the exclusion. Left in place, it would have
> kept the leg green if they stopped running, so `.l9/pr-classes.json` no longer
> declares it. `test_exclusions` is read only by `tools/analyze_receipt.py`; it
> never took part in the pull-request selection (`tools/pr_test_scope.py`).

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

## Merge protection

Org ruleset 21895545 ("L9 canonical CI required") lists no required status
check and no required workflow (read 2026-12-21). The operator retired the old
Core required check deliberately and will not restore it (decision FO-11:
"get the pr's to merge without it"). So the nightly receipt verdict this lane
makes authoritative is the test evidence; it does not gate a pull-request
merge, and nothing here depends on the ruleset. Rulesets are operator-owned;
this lane changes none.

**2026-12-22: FO-11 is reversed.** The founder decided on 2026-12-22 that Core's
check is to be required again on every repository. It is not live yet: the
ruleset, read again that day, is as described above. Record:
`P2-LK-REQUIRE-CORE-CHECK.md` and `AGENTS.md` §87.

## Acceptance

- A Core nightly full-suite run after merge shows no leg green while its
  receipt reads incomplete, unless that receipt carries a declared
  disposition (`enforce`).
- l9-cognitive-runtime, SEO-Bot, Website-Bot and l9-meta-injector receipts
  report counts and expected tests (cognitive-runtime by roots; the JS legs
  by the runner work above).
- Cursor-Governance's gap is explained above, test by test group.
- `ShallowCheckoutTests` proves core-self evaluation in a depth-1 checkout.

## Acceptance evidence (2026-12-22, nightly run 51031810112)

Owner from this date: lane session `CI-SELECTIVE-REUSE-01/P2B-RECEIPT-INTEGRITY`.
Run 51031810112 (schedule, Core `f0a4e02d`, 2026-12-22T10:16:27Z) is the first
nightly after #711 merged. "Enforced" is `analyze_receipt.py enforce` replayed
on each leg's downloaded receipt artifact.

| Leg | Job | Job verdict | Receipt | Expected | Missing | Enforced |
|---|---|---|---|---|---|---|
| .github | 157557660124 | success | `pass` | 335 | 0 | pass |
| Cognitive.Engine.Graphs | 157557659685 | success | `incomplete` | 6277 | 627 | all declared |
| Constellation.Gate | 157557660200 | success | `incomplete` | 1157 | 18 | all declared |
| Cursor-Governance | 157557659560 | failure | `incomplete` | 14131 | 726 | not accepted |
| Enrichment.Inference.Engine | 157557659591 | success | `incomplete` | 4316 | 8 | all declared |
| Gate_SDK | 157557659814 | success | `pass` | 655 | 0 | pass |
| l9-assurance | 157557659678 | success | `pass` | 129 | 0 | pass |
| l9-ci-debt-intelligence | 157557659633 | success | `pass` | 504 | 0 | pass |
| l9-ci-debt-lsp | 157557659647 | success | `pass` | 279 | 0 | pass |
| l9-ci-debt-resolver | 157557664895 | failure | `fail` | 555 | 0 | not accepted |
| l9-ci-sdk | 157557659541 | success | `pass` | 820 | 0 | pass |
| l9-cognitive-runtime | 157557659697 | success | `pass` | 471 | 0 | pass |
| l9-conformance | 157557660081 | success | `pass` | 251 | 0 | pass |
| l9-constellation-ingest | 157557659762 | success | `pass` | 21 | 0 | pass |
| l9-constellation-topology | 157557659516 | success | `pass` | 1111 | 0 | pass |
| l9-deploy | 157557659668 | failure | `fail` | 801 | 0 | not accepted |
| l9-graphiti-memory | 157557659825 | success | `incomplete` | 2831 | 24 | all declared |
| l9-harness | 157557659660 | success | `pass` | 132 | 0 | pass |
| l9-meta-injector | 157557659596 | failure | `incomplete` | unknown | unknown | not accepted |
| l9-node-template | 157557659707 | success | `pass` | 143 | 0 | pass |
| l9-observability-core | 157557659841 | success | `pass` | 80 | 0 | pass |
| l9-pr-repair | 157557659683 | success | `pass` | 312 | 0 | pass |
| l9-repo-template | 157557659594 | success | `pass` | 1017 | 0 | pass |
| l9-semantic-compiler-engine | 157557659924 | success | `pass` | 2036 | 0 | pass |
| l9-state | 157557659610 | success | `pass` | 257 | 0 | pass |
| Quantum-Website-Cursor | 157557659881 | failure | `fail` | unknown | unknown | not accepted |
| SEO-Bot | 157557659662 | failure | `incomplete` | unknown | unknown | not accepted |
| Website-Bot | 157557659619 | failure | `fail` | unknown | unknown | not accepted |

28 legs, 28 receipts, 21 green, 7 red. Every job verdict equals its receipt's
enforced verdict. The four green legs whose receipt reads `incomplete` each
carry a declared exclusion for every missing test. No leg is green over an
undeclared shortfall. `.github` runs its tests in `make validate`; its
completeness is measured on that phase.

Findings, each with its owner:

- **Core shipped no vitest reporter.** `pytest_report/` held the pytest,
  unittest and node:test reporters only, so the vitest opt-in described under
  "Non-pytest runners (B)" had nothing to name. The founder assigned it to this
  lane (2026-12-22): #739 adds `l9_analyze_vitest.mjs`, and
  l9-meta-injector#266 is that repository's opt-in. A full local run of its
  suite recorded 3,493 tests from all 239 expected files. The nightly after
  both merge is the acceptance evidence; it has not run yet.
- **SEO-Bot** needs the same one-line opt-in (`docs/analyze-receipt.md`, once
  #739 merges). Owner: SEO-Bot.
- **Website-Bot** failed its suite (2065 tests, 2 failed) and its receipt has no
  counts although it is declared `node-test`. The cause was Core's, not the
  repository's (F-739-1): the nightly runs in Core and states the consumer in
  `L9_VERIFICATION_REPOSITORY`, which `run.py` consumes before any phase, so the
  reporter lookup read Core's own name and attached nothing, for node:test since
  #711 and for vitest in #739's first version. #739 reads the consumer's name
  and proves it through `main()` with the nightly's environment. Website-Bot's
  two failing tests stay its own. Owner: Website-Bot.
- **Quantum-Website-Cursor** fails its contract: no `.l9/repo-workflow.json`.
  Owner: Quantum-Website-Cursor.

## Release rule (2026-12-22)

- **#730** (merged, `e0d4c9b3`): the release accepts an `incomplete` nightly
  receipt when every missing test is declared, the bar `enforce` applies.
- **#736** (open): a red nightly leg blocks that repository's releases. A
  release needs a qualifying receipt or its own passing test phase, and
  `publish` refuses a build that carries neither. Held until the SDK 2.5.0
  release is out.
- **Release key** (Core inputs and runner image): waits for the shared
  Core-inputs digest of lane session P2-REUSE-ACTIVATION.

## Release reuse in practice (2026-12-22, read-only)

Release run 51044198737 (l9-repo-template `870ef81b`) released Cursor-Governance
`22aae7f1` and ran its tests for 3,470 s. Why it refused reuse:

- That day's nightly leg (job 157557659560) tested `520caeed` at 10:16Z. Two
  commits landed before the release: `92a0a8ad` (10:57Z) and the version bump
  `22aae7f1` itself (11:19Z). The five changed files include `pyproject.toml`,
  `uv.lock` and a test, so neither the commit nor the tree could match.
- The other runs of the week were refused too: five tested other commits, one
  held no Cursor-Governance leg and one had no reuse key.
- An exact match would still have been refused: that leg was red over 44
  undeclared tests (Cursor-Governance#2298).

An exact match can happen on a repository that merges many times a day, but
only when the version bump is already the head at nightly time and the release
runs before the next merge. In the seven scheduled nights to 2026-12-22 the
next Cursor-Governance merge came 0.5 to 7.5 hours after the nightly started,
and its leg takes about 31 minutes, so on three of the seven nights the window
was under 15 minutes. Order alone can also miss it: v4.0.0 released `520caeed`,
the commit the nightly tested, but was published at 09:19Z, an hour before the
nightly started.

The nightly ran the same suite in 1,834 s. Why the release takes 1.9 times as
long is not established.

The exact-commit rule is unchanged (`receipt_catalog.yaml` `reuse_rule`; founder
decision FO-9). Options went to the founder; none is taken here.

# L6-CORE-STATE-ROOTS — declare l9-state test roots in Core pr-classes

Campaign: cic-convergence-12-10. Lane repository: Quantum-L9/l9-ci-core, base `main`.
Read-only: Quantum-L9/l9-state.

Brief-SHA256: 92dc86e7f708f738be7a4e703e99a211522877577723c93765fbd06a9d7f70a6

The hash covers the brief text from `Brief-Kind: builder` through the `## NON-GOALS` section,
with a trailing newline. It excludes the role, publication and operator-decision boilerplate
appended to that brief.

## Acceptance blocker removed

The Analyze receipt on l9-state reports `complete: unknown` / verdict `incomplete`, with this reason:

> no declared test roots for Quantum-L9/l9-state in Core's .l9/pr-classes.json, so nothing
> independent says which tests must run

That reason comes from run
[48431033498](https://github.com/Quantum-L9/l9-state/actions/runs/48431033498), artifact
`l9-core-analyze-receipt-48431033498-1-org-semgrep`, on l9-state #14. It is raised by
`tools/analyze_receipt.py` `declared_roots()`, which reads only Core's `.l9/pr-classes.json`.

## Change

One entry is added under `repositories` in `.l9/pr-classes.json`:

```json
"Quantum-L9/l9-state": {
  "mode": "off",
  "docs_allowlist": ["docs/**"],
  "test_roots": ["tests/**"],
  "audit_intensity": {
    "default": "standard",
    "rules": [
      {"tier": "critical", "paths": [".github/workflows/**"], "why": "CI workflows"},
      {"tier": "routine", "paths": ["docs/**"], "why": "documentation no check reads"}
    ]
  }
}
```

`mode: off` changes no classification. `tools/pr_class.py` `resolve_policy` returns
`repository off`, so every l9-state pull request still runs full. The opted-in list in
`org-ci.yml` (`PR_CLASS_REPOSITORIES`) holds only entries that are not `off`, so it is unchanged.

### Additions beyond the brief's entry

The brief's entry was `{"mode": "off", "test_roots": ["tests/**"]}`. Core's shipped-configuration
tests require two more keys. Both follow precedent a4ece21, which declared the `Quantum-L9/.github`
roots the same way.

- `audit_intensity`: required by `AuditIntensityIsInertTests` (every shipped entry declares it)
  and by `test_shipped_configuration_declares_valid_policies` (`docs/notes.md` is routine and
  `.github/workflows/x.yml` is critical for every repository). Its only reader is the
  `audit_intensity` function, and nothing in CI acts on it.
- `docs_allowlist: ["docs/**"]`: a routine tier holds only for a path that classes as docs
  (`_path_tier`), so `docs/notes.md` is routine only when it is on the allowlist. Under `mode: off`
  the allowlist changes no classification.

The pin test `tests/workflows/test_pr_class.py::KillSwitchTests::test_the_shipped_configuration_opts_in_shadow_only`
asserts the exact repository→mode map. It needs one line, `"Quantum-L9/l9-state": "off"`, as a4ece21
added for `.github`. That file was outside this lane's write paths. The CTO granted that one line
plus a docstring sentence (CTO ANSWER, recorded as CIC4), and both are in this PR.

## Evidence that `tests/**` covers every State test

- l9-state `main` @ `354a177e` and #14 head @ `1c421c9` have the same tests: #14 changes only
  `.l9/repo-workflow.json` and two docs. Every pytest file (`test_*.py`, `*_test.py`, `conftest.py`)
  is directly under `tests/`: 21 files. No `def test_` exists outside `tests/`.
- `pytest.ini` (the Core-stamped preset, which takes precedence over `pyproject.toml`) sets
  `testpaths = tests`.
- Core's own derivation, `tools/expected_tests.py` `derive(roots=["tests/**"])` at `1c421c9`,
  yields 21 files and 176 test identities.
- Run 48431033498's `pytest-sessions-test.jsonl` lists 267 collected items: 249 passed, 18 skipped,
  0 failed. All 267 are under `tests/`. With the parameter suffix folded (`expected_tests.identity`),
  they are 176 identities, byte-identical to the derived set (`diff` empty). The receipt therefore
  computes `expected = collected = 176`, `missing = 0`.
- l9-state's own lane spec, `docs/campaigns/state-first/S-BUDGET/LANE-SPEC.md` on #14 (lines 58-86),
  records the same 267 → 176 fold and requests this entry.

## Verification

- `pytest tests/workflows/test_pr_class.py tests/workflows/test_pr_class_readers.py
  tests/tools/test_receipt_completeness.py tests/tools/test_analyze_receipt.py
  tests/tools/test_pr_class_promotion.py tests/tools/test_shadow_mismatch.py`: all pass, including
  the updated pin test.
- Full suite: NOT RUN in-session (gate); CI owns it.

## After merge

Re-run Analyze on l9-state #14 (`Organization CI (Core)`, `.github/workflows/org-ci.yml`) so the
receipt reads the new Core sha. The expected result is `complete: true` with
`expected = collected = 176` and `missing = 0`.

## Decisions resolved without escalation

- `docs_allowlist` and `audit_intensity` were added. The shipped-configuration contract requires
  them, and they have no effect under `mode: off`.
- The routine rule names only `docs/**`, not `*.md`, so it claims no root file that a State check
  might read.
- No `test_phase`: State's tests run in the final `test` phase, which is the default.

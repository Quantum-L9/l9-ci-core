# L2 F-006: PR test scope candidates are the consumer's executable tests

Brief-SHA256: 68b6e9d97508e3f3978c61e0c94ab2a1096b941025c76ad97ce5d5ec576649e2

Campaign CENTRAL-CORE-VERIFICATION-CONSOLIDATION (CCVC), lane L2 F-006. It is
groundwork for L3 and contains no L3 work: no selector that adds tests, and no
receipt change.

## What changed

Before this change, `tools/pr_test_scope.py` built its candidate set from every
tracked file whose name looks like a test (`test_*.py`, `*_test.py`). That set
included files the consumer's own pytest configuration excludes from discovery,
such as archives and `--ignore`d scripts. Those files entered the import graph,
were selected or ignored, and were counted in `total`.

Now the candidates are the files that pytest's own recursion from the rootdir
collects under the consumer's configuration at the head revision:

| Rule | Source | Notes |
|---|---|---|
| `python_files` | consumer config, else pytest's default `test_*.py *_test.py` | A configured value replaces the default, as in pytest. |
| `norecursedirs` | consumer config, else pytest's default (`*.egg .* _darcs build CVS dist node_modules venv {arch}`) | Matched like pytest's `fnmatch_ex`: a pattern without `/` matches each directory's basename, and one with `/` matches the path tail. |
| `addopts --ignore` / `--ignore-glob` | consumer config | A path and everything beneath it; the glob is matched against the repository path. |

- **Configuration reader.** The configuration is read through
  `tools/expected_tests.py` `pytest_options`, which is factored out of
  `read_rules` with unchanged behaviour. It reads the first of `pytest.ini`,
  `pyproject.toml` (`[tool.pytest.ini_options]` or `[tool.pytest]`), `tox.ini`
  `[pytest]` and `setup.cfg` `[tool:pytest]` that configures pytest. That is now
  Core's one reader of a consumer's pytest configuration. No new configuration
  surface was added, and no consumer path is hardcoded.
- **Decision output.** A test-shaped file outside the scope is never a
  candidate. It is not selected, ignored, counted in `total` or written to the
  argsfile. The decision lists it under `excluded` with its reason, and states
  the rules applied under `discovery`.
- **Unreadable configuration.** An unreadable configuration means the full
  suite runs (a `ScopeError`), as before for any doubt.

### Deliberately not applied (lane-local decisions)

- **`testpaths`.** pytest uses `testpaths` only for an invocation that names no
  path. The consumer's test target names its own paths (CG's `make test-fast`
  passes `REPO_TEST_FAST_PATHS`). Narrowing on `testpaths` could therefore drop
  tests the phase really runs, the opposite of this lane's goal. The brief listed
  `testpaths`; this departure is recorded here and in the PR. CG sets
  `testpaths = ["."]`, so it would change nothing there either.
- **`conftest.py` `collect_ignore`.** It is computed at run time, so it is not
  configuration this tool can read. It would also be wrong to apply. CG's root
  `conftest.py` ignores `environment/program-execution`, yet CG's `test-fast`
  names `environment/program-execution/tests` explicitly, and pytest collects
  explicitly named paths regardless. Applying it would drop executed tests.
- **Explicitly named paths.** pytest collects a path named on the command line
  even inside an excluded directory, or one passed to `--ignore`. This was
  measured with pytest 9 in CG's locked venv: `pytest keep` collected 0 under
  `--ignore=keep/test_ign.py`, while `pytest keep/test_ign.py` collected 1.
  Core cannot see the phase's arguments until L3, so a consumer that names an
  excluded path explicitly, contradicting its own configuration, is not
  modelled.

## Proof on a real Cursor-Governance checkout

- CG `86db90c8f0a7f74c2ba47d41b660d7d435e04638` (main, 2026-12-10), with a local
  probe commit `9ed7735394fe6510b312115efa99cba85b10423f` on top. The probe adds
  one trailing newline to `ops/scripts/pr_threads.py`, is never pushed, and
  exists only to give the selector a change to decide on.
- Core before: `tools/pr_test_scope.py` at `4ef56f00` (main). After: this branch.

```bash
python3 -I <core>/tools/pr_test_scope.py --workspace <cg> \
  --base 86db90c8f0a7f74c2ba47d41b660d7d435e04638 --head HEAD --output-dir <out>
```

| | before (`4ef56f00`) | after (this PR) |
|---|---|---|
| mode, reason | scoped, "1 changed path(s) reach 3 test file(s)" | scoped, "1 changed path(s) reach 3 test file(s)" |
| `total` (candidates) | 1,011 | **996** |
| selected / ignored | 3 / 1,008 | 3 / 993 |
| `excluded` | not reported | **15** |
| argsfile lines | 2,017 | 1,987 |

The files that drop out of the candidate set are exactly the 15 in `excluded`.
The difference between the before and after candidate sets equals the
`excluded` list.

`discovery` after:

```json
{"config": "pyproject.toml", "python_files": ["test_*.py", "*_test.py"],
 "norecursedirs": ["_archived", "_archive", "archive", "archived", "current_work", "C_GOV_FILES",
                   ".cursor-commands", ".cursor", ".claude", ".git", "docs"],
 "ignore": ["workflows/dags/test_pipeline_dag.py", "skills/l9-cli-optimization/scripts/self_test.py",
            "skills/l9-plan/scripts/self_test.py", "skills/l9-repository-renovation/scripts/self_test.py",
            "skills/l9-structured-reasoning/scripts/self_test.py", "skills/l9-intelligence-harvest/scripts/self_test.py"],
 "ignore_glob": []}
```

### The 15 excluded files

| File | Reason |
|---|---|
| `commands/_archived/do-templates/test_example.py` | norecursedirs _archived (commands/_archived) |
| `ops/secrets/_archived/capability-broker/tests/test_broker_mcp_facade.py` | norecursedirs _archived (ops/secrets/_archived) |
| `ops/secrets/_archived/capability-broker/tests/test_probe_broker_readiness.py` | norecursedirs _archived (ops/secrets/_archived) |
| `skills/_archived/l9-cli-optimization/scripts/self_test.py` | norecursedirs _archived (skills/_archived) |
| `skills/_archived/l9-idea-foundry/scripts/self_test.py` | norecursedirs _archived (skills/_archived) |
| `skills/_archived/l9-idea-foundry/scripts/test_factory_qualification.py` | norecursedirs _archived (skills/_archived) |
| `skills/_archived/l9-pe-campaign-activate/scripts/test_compile_activation_files.py` | norecursedirs _archived (skills/_archived) |
| `skills/_archived/l9-pe-campaign-activate/scripts/test_compile_brief.py` | norecursedirs _archived (skills/_archived) |
| `skills/_archived/l9-pe-campaign-activate/scripts/test_skill_contract.py` | norecursedirs _archived (skills/_archived) |
| `skills/_archived/l9-pe-nuggets/scripts/test_extract_nuggets.py` | norecursedirs _archived (skills/_archived) |
| `skills/l9-intelligence-harvest/scripts/self_test.py` | --ignore=skills/l9-intelligence-harvest/scripts/self_test.py |
| `skills/l9-plan/scripts/self_test.py` | --ignore=skills/l9-plan/scripts/self_test.py |
| `skills/l9-repository-renovation/scripts/self_test.py` | --ignore=skills/l9-repository-renovation/scripts/self_test.py |
| `skills/l9-structured-reasoning/scripts/self_test.py` | --ignore=skills/l9-structured-reasoning/scripts/self_test.py |
| `workflows/dags/test_pipeline_dag.py` | --ignore=workflows/dags/test_pipeline_dag.py |

At this CG revision no test-shaped file is tracked under `docs/`, so the `docs`
entry of `norecursedirs` removes nothing here. The brief's "1,001 after path
exclusions" was not reproduced at this sha. The figure measured with the
consumer's own configuration is 996.

### Cross-check against real pytest

I ran `pytest skills ops commands workflows --collect-only -q -p no:cacheprovider`
with CG's locked venv (pytest 9) at CG `86db90c` plus the probe commit. These are
the four top-level directories that hold every excluded file. It reported 1,417
tests in 99 files.

- None of the 15 excluded files was collected.
- Every file pytest collected is a candidate after this change. No executable
  test was dropped.
- 17 candidates reported no items. All are `skills/*/scripts/*self_test.py`
  files:
  - 15 are entries of CG's root `conftest.py` `collect_ignore`, which is not
    applied, for the reason given above.
  - 2 (`skills/l9-git-work-preserve/scripts/pack_self_test.py` and
    `skills/l9-pipeline-audit/scripts/shelf_plans_self_test.py`) define no
    test-named function, so pytest collects the module and finds no test item.
    That is item level, not file discovery.

So the candidate set is a superset of what pytest's recursion collects, and is
wider only by those 17 files. That is the safe direction: every approximation
selects more, never less.

## Regression tests (collected by the required check)

`tests/tools/test_pr_test_scope.py` is already in `Repo.mk` `REPO_TEST_MODULES`.
The new `ExecutableScopeTests` class adds:

| Test | Pins |
|---|---|
| `test_configured_exclusions_are_never_candidates` | `norecursedirs` (`docs`, `_archived`), `addopts --ignore` and `--ignore-glob` from `pyproject.toml`. The four test-shaped files, all importers of the changed module, are excluded with their reasons, absent from `total` and the argsfile, and `discovery.config` names the file. |
| `test_without_configuration_pytest_default_norecursedirs_apply` | With no configuration, pytest's defaults exclude `build/` and `.hidden/`, while `docs/` and `_archived/` stay candidates. |
| `test_testpaths_does_not_narrow_the_candidates` | `testpaths = tests` (`pytest.ini`) does not drop `integration/`. |
| `test_python_files_replaces_the_default_patterns` | `setup.cfg` `python_files = check_*.py` makes `check_core.py` a candidate and `test_*.py` excluded. |
| `test_unreadable_configuration_runs_the_full_suite` | A malformed `pyproject.toml` is `full`. |

Against Core main's selector (`4ef56f00`), four of the five fail (3 failures and
1 error). `test_testpaths_does_not_narrow_the_candidates` passes on both, as it
pins behaviour that is unchanged. All five pass on this branch.

## F-001 witness

`tests/actions/test_f001_selection_catalog_omission.py` is unchanged and still
an expected failure. This lane does not make Core add a test outside the
consumer's catalog; that is L3. Result:
`OK (expected failures=1)` in the targeted run of the selector, receipt, runner
scope and witness modules (180 tests).

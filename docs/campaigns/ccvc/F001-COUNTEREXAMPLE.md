# F-001 counterexample: a scoped Analyze test phase omits affected tests outside the consumer's fast catalog

Brief-SHA256: 23e8fc01b881c26589453b74473ef3b13b407ab3436ded95e4eff98e529e2963

Campaign CENTRAL-CORE-VERIFICATION-CONSOLIDATION (CCVC), lane P0 F-001, step one
(counterexample only). This lane contains no selector fix and no Cursor-Governance
edit.

## Verdict: PROVEN, with one correction to the finding

At Core `72bb0c4f58af3b3f3e28418da3b639db8e45881c` (main) and Cursor-Governance
`15810c8e8b4454017c07d373ea5d1a2c97fa8029` (main), a Cursor-Governance change can
reach an affected test T outside `REPO_TEST_FAST_PATHS`. T is selected but never
collected. The required test phase (`make test-fast`) passes, and with it the job,
while T fails on that same head.

Correction: the finding says `analyze_receipt` "still reports complete". It does
not. The receipt is `incomplete` and lists T's test ids under `missing`. That
signal changes nothing, for two reasons:

1. `_incomplete_reasons` adds "the run was scoped" to every scoped run, so
   `incomplete` is the verdict of every scoped run, including a correct one. The
   omission cannot be told apart at verdict level.
2. org-ci's receipt step always exits 0, so `missing > 0` never fails the job.

The omission is detected but advisory.

## 1. How the live check composes the test invocation

| Step | Where | What it does |
|---|---|---|
| Consumer contract | CG `.l9/repo-workflow.json` | `l9.repo-execution/v2`, facade `make-v2`. |
| Phases | Core `.github/actions/run-repository-verification/run.py` `v2_run_phases` | On a judged event (`pull_request`, `merge_group`, `push`): `setup validate check test-fast`. |
| Final phase argv | `run_v2` | `["make", "test-fast"]` in the consumer workspace. |
| Catalog | CG `Makefile` `test-fast: repo-test-fast`; CG `Repo.mk:212-289` | `pytest $(REPO_TEST_FAST_PATHS) -n auto … --cov=. … --cov-fail-under=55`. The paths are a literal list; pytest collects only beneath them. |
| Scope policy | Core `.l9/pr-test-scope.json` | `Quantum-L9/Cursor-Governance: on`. |
| Scope decision | `plan_test_scope` → `compute_test_scope` → `python3 -I tools/pr_test_scope.py --workspace . --base <base> --head HEAD --output-dir <tmp>` | Only on `pull_request` and `merge_group`. The base is `pull_request.base.sha` or `merge_group.base_sha`. |
| Selection | `tools/pr_test_scope.py` `decide` (lines 407-481) | Selects tests over every tracked test file in the repository (1,011 for CG). It does not consider the consumer's catalog. |
| Argsfile | `write_argsfile` (lines 484-500) | One `--ignore=<abs>` and one `--deselect=<rel>` per unselected file, then `--no-cov`. It contains no positional path, so it can only remove tests. |
| Application | `run_test_phase` | `PYTEST_ADDOPTS="<existing> @<argsfile>"`, then `make test-fast`. A scoped run that fails with `no tests ran` (or another misfire pattern) is rerun unscoped, which is still the catalog only. |
| Receipt | `tools/analyze_receipt.py` `completeness_for` | Expected set: the tests at the tested revision under Core's declared `test_roots` (`.l9/pr-classes.json`), filtered to `selected_paths` on a scoped run. `missing` is expected minus collected. Every scoped run is `incomplete` ("the run was scoped"). The verdict is `incomplete` whenever the job succeeded. |
| Enforcement | org-ci `receipt` step | Writes the receipt and exits 0. Only a failed upload fails the job. |

So three separate mechanisms each decide part of "what runs": the consumer's
catalog, Core's selector and Core's receipt. None of them adds a selected file
that the catalog does not name.

## 2. Counterexample (run locally with Core's real tools and real pytest)

### Inputs

- Core: `/home/user/l9-ci-core` at `72bb0c4f…`.
- CG: a scratch clone of `15810c8e…` with its locked venv (`make venv`).
- Change C: a local commit `c95b9805f1e5ec04fa70b3e129dc97b03aa852be`, never
  pushed. In `ops/scripts/pr_threads.py`, `execute`'s `comment` branch no longer
  posts:
  ```diff
  -    comment(slug, args.pr, body, run=run)
  +    # F-001 counterexample: the comment action no longer posts.
       return 0
  ```
- T: `ops/scripts/tests/test_pr_threads.py`. It is not under any
  `REPO_TEST_FAST_PATHS` entry, because `ops/scripts/tests` is listed only as
  literal files.

`ops/scripts/pr_threads.py` was found by running Core's own `Graph` over every
non-test module. It is one of 61 modules whose impact set holds at most 6 test
files, with at least one inside the catalog and one outside it.

### Selector

```bash
python3 -I tools/pr_test_scope.py --workspace <cg> \
  --base 15810c8e8b4454017c07d373ea5d1a2c97fa8029 --head HEAD --output-dir <scope>
```

```json
{"mode": "scoped", "reason": "1 changed path(s) reach 3 test file(s)",
 "selected": ["environment/agents/adapters/claude-code/tests/test_memory_record_reuse_lanes.py",
              "ops/scripts/tests/test_pr_threads.py",
              "ops/scripts/tests/test_pr_threads_cited_commits.py"],
 "total": 1011, "changed": 1, "no_cov": true, "ignored": [1008 files]}
```

Two of the three selected files are outside the catalog. The argsfile has 2,017
lines: an `--ignore=`/`--deselect=` pair for each of the 1,008 unselected files,
then `--no-cov`. No line names a selected file:

```
--ignore=<cg>/autonomy/tests/chaos/test_lease_identity.py
--deselect=autonomy/tests/chaos/test_lease_identity.py
...
--ignore=<cg>/workflows/dags/test_pipeline_dag.py
--deselect=workflows/dags/test_pipeline_dag.py
--no-cov
```

### Required phase, through the runner's own functions

`drive.py` loads Core's `run.py` and calls `v2_run_phases("make-v2",
"pull_request")`, `plan_test_scope(...)` and `run_reported_test_phase("test-fast",
["make","test-fast"], …)`. It runs with `GITHUB_EVENT_NAME=pull_request`, a
`pull_request.base.sha` of `15810c8e…` and a `RUNNER_TEMP`. `setup`, `validate`
and `check` were not run and are recorded as `not_run`.

```
phases: ('setup', 'validate', 'check', 'test-fast')
pr-test-scope: run 3 of 1011 test file(s) (1 changed path(s) reach 3 test file(s)); coverage off
… -m pytest tests/ops/autonomy tests/ops/memory … tests/ops/secrets -n auto --dist=loadgroup … --cov-fail-under=55
6 passed in 9.80s
TEST PHASE RESULT: pass
```

Collected test ids (the controlling session of `pytest-sessions-test-fast.jsonl`):

```
ops/scripts/tests/test_pr_threads_cited_commits.py::test_a_citation_that_cannot_be_checked_fails_closed
ops/scripts/tests/test_pr_threads_cited_commits.py::test_a_container_local_line_is_exempt
ops/scripts/tests/test_pr_threads_cited_commits.py::test_a_hand_made_remote_tracking_ref_publishes_nothing
ops/scripts/tests/test_pr_threads_cited_commits.py::test_a_pushed_but_unfetched_commit_is_posted
ops/scripts/tests/test_pr_threads_cited_commits.py::test_a_reply_citing_a_published_commit_is_posted
ops/scripts/tests/test_pr_threads_cited_commits.py::test_a_reply_citing_an_unpublished_commit_posts_nothing
```

No id from T or from `test_memory_record_reuse_lanes.py` was collected.

### T fails on this head and passes at base

```
$ (head c95b9805) .venv/bin/python -m pytest ops/scripts/tests/test_pr_threads.py -q
FAILED ops/scripts/tests/test_pr_threads.py::test_comment_posts_issue_route
FAILED ops/scripts/tests/test_pr_threads.py::test_receipt_present_still_decides_without_a_live_get
2 failed, 19 passed
$ (base 15810c8e) … -m pytest ops/scripts/tests/test_pr_threads.py -q
21 passed
```

### Receipt (`analyze_receipt.py write`, then `validate`: valid `l9.core-analyze-receipt/v3`)

```
verdict incomplete
phase test-fast (pass): counts known (collected 162, executed 6, passed 6, failed 0, errored 0, skipped 0, deselected 156, partial)
completeness incomplete: 6 of 25 expected test(s) collected, 19 missing
```

```json
"completeness": {"status": "incomplete", "expected": 25, "collected": 6, "missing": 19,
  "reason": "19 expected test(s) not collected; the run was scoped",
  "missing_sample": ["environment/agents/adapters/claude-code/tests/test_memory_record_reuse_lanes.py::… (5)",
                     "ops/scripts/tests/test_pr_threads.py::test_comment_posts_issue_route", "… (16 T ids)"]},
"obligations": [revision_bound satisfied, scope_recorded satisfied, expected_derived satisfied,
                collection_complete unsatisfied, tests_passed satisfied],
"verdict": {"job_status": "success", "repository_verification": "pass", "result": "incomplete"}
```

The receipt was written with `RECEIPT_JOB_STATUS=success`,
`RECEIPT_VERIFY_STATUS=pass`, `CORE_SHA=72bb0c4f…`, `--core <core checkout>` and
the same `RUNNER_TEMP` report directory.

## 3. Exposure

Counted with Core's own `pr_test_scope.tracked_files` and `is_test_file`, and the
literal `REPO_TEST_FAST_PATHS` printed by
`make -f Repo.mk --eval 'fp:;@echo $(REPO_TEST_FAST_PATHS)' fp` at CG `15810c8e`:

| | Files |
|---|---|
| Tracked test files (the selector's universe; matches the observed `/1,011`) | 1,011 |
| Under a `REPO_TEST_FAST_PATHS` entry | 645 |
| **Outside: impact-selectable, never collected by the required phase** | **366** |
| … of which import-reachable from at least one non-test module (selected when that module changes) | 332 |
| … of which selectable only by a change to the test file itself, or by a literal naming a changed file | 34 (marked `*` below) |

Every tracked test file is impact-selectable: the selector selects a changed
test file itself. All 181 files on CG's shrink-only
`ops/config/pr-test-coverage-baseline.json` ("ran in no pull-request CI job") are
in this set. The other 185 are outside that baseline's view. This lane did not
determine why, but they are not collected by the required Analyze test phase.

The full list is in the appendix.

## 4. Regression witness

`tests/actions/test_f001_selection_catalog_omission.py`. It is listed in
`Repo.mk` `REPO_TEST_MODULES`, which is run by `repo-test`, the required check's
`make test`. It is also listed in `REPO_TEST_FAST_PATHS` and mirrored in
`tests/repo_execution/test_core_self_hosting.py`.

The consumer is a hermetic git repository built per test:
- `pkg/core.py`;
- `tests/fast/test_fast.py`, inside the catalog and affected;
- `tests/fast/test_other.py`, inside the catalog and not affected;
- `tests/slow/test_slow.py`, outside the catalog, affected, and the only test that sees the defect;
- a `Makefile` whose `test-fast` names only `tests/fast`.

Core's CI interpreter has no pytest, so the recipes run a pytest stand-in with
pytest's path semantics: positional paths, `@argsfile`, `--ignore`, `--deselect`,
exit 5 on an empty run, exit 1 on a failure. Selection and planning are Core's
real `compute_test_scope` and `plan_test_scope`, which run the real
`tools/pr_test_scope.py`. Execution is the real `run_test_phase` and `run_phase`
running real `make`.

| Test | State today | After the selector fix |
|---|---|---|
| `test_selector_marks_the_out_of_catalog_test_affected` | pass | pass |
| `test_unscoped_full_suite_detects_the_defect` (control: the stand-in does catch the defect) | pass | pass |
| `test_scoped_required_phase_runs_every_affected_test` (F-001 acceptance) | **fails**, committed as `@unittest.expectedFailure` | passes, and the decorator must be removed |

The acceptance test fails today because the selected file is never collected:

```
AssertionError: Lists differ: ['tests/slow/test_slow.py'] != []
- ['tests/slow/test_slow.py']
+ [] : selected test files the required phase never collected
```

`expectedFailure` is strict in unittest: an expected failure that passes is an
unexpected success, which makes `wasSuccessful()` false. With the catalog
widened so the phase collects `tests/slow` (a stand-in for the fix), the run
reports `FAILED (unexpected successes=1)`. So the fix lane cannot land without
removing the decorator.

Decision (CTO ANSWER, B24 witness question, 2026-12-10): **Option A**. Core's
required check can go red, so the brief required a CTO-QUESTION before committing
a failing witness. The answer was to keep the witness as a strict expected
failure:

- While the omission exists, the acceptance test fails as expected.
- When the L3 selector fix lands, the test passes, which unittest reports as an
  unexpected success.
- Strict mode then turns `repo-test` red, so the fix PR must remove the
  `@unittest.expectedFailure` marker.

The rejected Option B was to commit the test failing outright and leave Core red
until the fix landed.

## Reproduction scripts

`exposure.py` computes the exposure:

```python
import json, subprocess, sys
from pathlib import Path
sys.path.insert(0, "<core>/tools")
import pr_test_scope as s
ws = Path(sys.argv[1])
fast = subprocess.run(["make","--no-print-directory","-f","Repo.mk","--eval",
    "fp:;@echo $(REPO_TEST_FAST_PATHS)","fp"],cwd=ws,capture_output=True,text=True).stdout.split()
tests = sorted(p for p in s.tracked_files(ws) if s.is_test_file(p))
infast = lambda p: any(p == f or p.startswith(f.rstrip("/") + "/") for f in fast)
out = [t for t in tests if not infast(t)]
print(json.dumps({"tests_total": len(tests), "outside_fast": len(out), "outside": out}))
```

`drive.py` drives the runner. Run it from the CG workspace with
`RUNNER_TEMP`, `GITHUB_EVENT_NAME=pull_request` and `GITHUB_EVENT_PATH` (holding
`{"pull_request":{"base":{"sha":"15810c8e…"}}}`) set:

```python
import importlib.util, os, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("rrv", "<core>/.github/actions/run-repository-verification/run.py")
rrv = importlib.util.module_from_spec(spec); spec.loader.exec_module(rrv)
ws = Path(sys.argv[1]); phases = rrv.v2_run_phases("make-v2", "pull_request")
rrv.reset_analyze_report(); ledger = rrv.PhaseLedger(phases)
for p in phases[:-1]:
    ledger.record(p).update({"phase_status": "not_run"})
rec = ledger.record(phases[-1])
scope = rrv.plan_test_scope(ws, "Quantum-L9/Cursor-Governance", os.environ, rec)
rrv.run_reported_test_phase(phases[-1], ["make", phases[-1]], ws, None, scope, rec)
ledger.write()
```

The receipt is then written with
`python3 -I <core>/tools/analyze_receipt.py write --out <dir> --core <core>`, using
the `RECEIPT_*`, `GITHUB_*` and `CORE_SHA` environment listed in that tool's
docstring.

## Appendix: the 366 exposed test files

`*` marks the 34 files reachable only by changing the file itself, or by a
literal naming a changed file.

```
commands/_archived/do-templates/test_example.py *
environment/agents/adapters/claude-agent-sdk/tests/test_l9_agent.py
environment/agents/adapters/claude-code/tests/test_account_drift_and_platform_blocks.py
environment/agents/adapters/claude-code/tests/test_ci_parity_hooks.py
environment/agents/adapters/claude-code/tests/test_claude_preservation_contract.py
environment/agents/adapters/claude-code/tests/test_cli_bootstrap.py *
environment/agents/adapters/claude-code/tests/test_context7_stack_pretool.py *
environment/agents/adapters/claude-code/tests/test_cursor_skill_router.py
environment/agents/adapters/claude-code/tests/test_governance_handoff_writeback.py
environment/agents/adapters/claude-code/tests/test_hook_exec_failclosed.py
environment/agents/adapters/claude-code/tests/test_hook_interpreter_contract.py
environment/agents/adapters/claude-code/tests/test_hook_timing_ledger.py
environment/agents/adapters/claude-code/tests/test_hydration_scope_matches_bootstrap.py
environment/agents/adapters/claude-code/tests/test_install_mounts.py
environment/agents/adapters/claude-code/tests/test_install_receipt.py
environment/agents/adapters/claude-code/tests/test_memory_enforcement.py
environment/agents/adapters/claude-code/tests/test_memory_front_door.py
environment/agents/adapters/claude-code/tests/test_memory_prefetch_guard.py
environment/agents/adapters/claude-code/tests/test_memory_record_reuse_lanes.py
environment/agents/adapters/claude-code/tests/test_memory_relay_gate.py
environment/agents/adapters/claude-code/tests/test_memory_writeback_announcement.py
environment/agents/adapters/claude-code/tests/test_memory_writeback_multi_repo.py
environment/agents/adapters/claude-code/tests/test_memory_writer_identity.py
environment/agents/adapters/claude-code/tests/test_overlay_hosted_settings_env.py
environment/agents/adapters/claude-code/tests/test_post_publish_stop_state_machine.py
environment/agents/adapters/claude-code/tests/test_publish_handoffs.py
environment/agents/adapters/claude-code/tests/test_session_end_close.py
environment/agents/adapters/claude-code/tests/test_session_start_hosted_truth.py *
environment/agents/adapters/claude-code/tests/test_session_start_partial_emit.py
environment/agents/adapters/claude-code/tests/test_settings_template_child_allow_rules.py *
environment/agents/adapters/claude-code/tests/test_setup_field_render.py
environment/agents/adapters/claude-code/tests/test_setup_stub_revision_drift.py
environment/agents/adapters/claude-code/tests/test_skill_reconciliation.py
environment/agents/adapters/claude-code/tests/test_skill_router.py
environment/agents/adapters/claude-code/tests/test_validator_verdicts.py
environment/agents/cursor-subagents/tests/test_result_bridge.py *
environment/agents/cursor-subagents/tests/test_result_correlation.py *
environment/agents/deployment/tests/test_deployment.py
environment/agents/generated-data/ingress/tests/test_ingress.py
environment/agents/generated-data/ingress/tests/test_ingress_receipt_contract.py
environment/agents/generated-data/ingress/tests/test_pipeline_import_order.py
environment/agents/generated-data/ingress/tests/test_receipt_paths.py *
environment/agents/generated-data/tests/conformance/test_wave3_conformance.py
environment/agents/generated-data/tests/golden/test_golden_pipeline.py
environment/agents/generated-data/tests/instantiation/test_final_instantiation.py
environment/agents/generated-data/tests/integration/test_memory_delivery_protocol.py
environment/agents/generated-data/tests/integration/test_memory_outbox_drain.py
environment/agents/generated-data/tests/negative/test_fail_closed.py
environment/agents/generated-data/tests/routing/test_end_to_end_routing.py
environment/agents/generated-data/tests/test_ingest_memory_candidate.py
environment/agents/integration/test_agent_closed_loop.py
environment/agents/integration/test_generated_data_execution.py
environment/agents/lifecycle/tests/test_host_lifecycle.py
environment/agents/lifecycle/tests/test_host_native_lifecycle.py
environment/agents/lifecycle/tests/test_host_role_flows.py
environment/agents/lifecycle/tests/test_lifecycle.py
environment/agents/lifecycle/tests/test_receipt_ids.py
environment/agents/readiness/tests/test_readiness.py
environment/agents/results/tests/test_cursor_subagent_adapter.py
environment/agents/results/tests/test_gateway.py
environment/agents/runtime_paths_test.py *
environment/program-execution/adapters/chatgpt/tests/test_handoff.py *
environment/program-execution/adapters/chatgpt/tests/test_provider.py
environment/program-execution/adapters/ci/generic-shell/tests/test_driver.py *
environment/program-execution/adapters/ci/github-actions/tests/test_dispatch_correlation.py
environment/program-execution/adapters/ci/github-actions/tests/test_driver.py *
environment/program-execution/adapters/claude-code/tests/test_driver.py
environment/program-execution/adapters/claude-code/tests/test_inference_route.py
environment/program-execution/adapters/claude-code/tests/test_turn_budget.py
environment/program-execution/adapters/claude-code/tests/test_worker_exec_env.py
environment/program-execution/adapters/claude-code/tests/test_worker_exec_env_audit.py *
environment/program-execution/adapters/codex/tests/test_driver.py
environment/program-execution/adapters/cursor-background/tests/test_provider.py
environment/program-execution/adapters/cursor-foreground/tests/test_provider.py
environment/program-execution/adapters/deployment/target-specific/tests/test_target_adapter_factory.py *
environment/program-execution/adapters/gemini/tests/test_driver.py
environment/program-execution/adapters/github/checks/tests/test_checks.py *
environment/program-execution/adapters/github/common/tests/test_auth_probe.py
environment/program-execution/adapters/github/deployments/tests/test_deployments.py *
environment/program-execution/adapters/github/remote-actions/tests/test_remote_actions.py *
environment/program-execution/adapters/manus/tests/test_driver.py
environment/program-execution/campaigns/scripts/test_close_campaign.py
environment/program-execution/compiler/tests/conformance/test_characterization.py
environment/program-execution/compiler/tests/conformance/test_counterexamples.py *
environment/program-execution/compiler/tests/conformance/test_graduation.py
environment/program-execution/compiler/tests/conformance/test_shadow.py
environment/program-execution/compiler/tests/test_architecture_coverage.py
environment/program-execution/compiler/tests/test_architecture_extractor.py
environment/program-execution/compiler/tests/test_architecture_intent.py
environment/program-execution/compiler/tests/test_blueprint_validation.py
environment/program-execution/compiler/tests/test_cli.py
environment/program-execution/compiler/tests/test_intent_schema.py
environment/program-execution/compiler/tests/test_lowering_dispositions.py
environment/program-execution/compiler/tests/test_lowering_paths.py *
environment/program-execution/compiler/tests/test_mission_admission.py
environment/program-execution/compiler/tests/test_mission_binding.py
environment/program-execution/compiler/tests/test_program_action.py
environment/program-execution/compiler/tests/test_repo_truth.py
environment/program-execution/compiler/tests/test_resolver.py
environment/program-execution/compiler/tests/test_synthesizer.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_already_satisfied.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_approval.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_authority_and_kernel_lineage.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_authority_inflation.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_bootstrap_admission.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_campaign_fan_in.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_campaign_status.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_changed_files.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_controller_identity.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_controller_success.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_decision_unknown.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_declared_verify_checks.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_deferral_repairs.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_do_not_build_verify.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_evidence_realization.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_exec_env_root.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_exec_env_truncation.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_execution_attempts.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_execution_recovery.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_fail_task.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_gate_derivation.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_generator_reproducibility.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_import_graph.py *
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_kernel_verdict.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_leases_and_approval.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_ledger_tamper.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_legacy_reconciliation.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_pe_clean_startup.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_persistence_convergence.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_pipeline_assembly_fill.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_preflight.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_prepare_reuse.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_program_control.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_program_lock_drift.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_program_lock_schema.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_projection_context_lineage.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_recovery.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_recovery_authority.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_relock_semantic_delta.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_resume_admission.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_retry_prior_evidence.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_scope.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_scoped_invalidation.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_source_contract_idempotent.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_source_contract_placeholder.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_state_transactions.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_state_transition.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_task_readiness_semantics.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_terminal_authority.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_unified_loop_seams.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_v3_hardening_repairs.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_verify_committed_work.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_verify_lifecycle.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_waived_gate.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_wave_dependency.py
environment/program-execution/core/program-execution-controller-template/scripts/tests/test_worker_brief_target_paths.py
environment/program-execution/core/tests/test_autonomy_rail.py
environment/program-execution/core/tests/test_blueprint_identity.py
environment/program-execution/core/tests/test_manifest_inputs.py
environment/program-execution/core/tests/test_pair_alignment.py *
environment/program-execution/core/tests/test_replan_contract.py
environment/program-execution/core/tests/test_replan_handoff.py
environment/program-execution/core/tests/test_replan_integration.py
environment/program-execution/core/tests/test_replan_lifecycle.py
environment/program-execution/integrations/agent-identity/tests/test_identity_binding.py
environment/program-execution/integrations/autonomy-control-plane/tests/test_bridge.py
environment/program-execution/integrations/bootstrap/tests/test_status_probe.py
environment/program-execution/integrations/cursor-task-tools/tests/test_transports.py
environment/program-execution/integrations/graphiti/tests/test_context_reader.py *
environment/program-execution/integrations/subagent-generated-data/tests/test_campaign_summary.py
environment/program-execution/integrations/subagent-generated-data/tests/test_outcome_publisher.py
environment/program-execution/mission/tests/test_binding.py
environment/program-execution/mission/tests/test_mission.py
environment/program-execution/peer_execution/autonomy/tests/test_authority_semantics.py
environment/program-execution/peer_execution/autonomy/tests/test_bootstrap.py
environment/program-execution/peer_execution/autonomy/tests/test_claim_lease.py
environment/program-execution/peer_execution/autonomy/tests/test_cli.py
environment/program-execution/peer_execution/autonomy/tests/test_join_merge.py
environment/program-execution/peer_execution/autonomy/tests/test_scheduler.py
environment/program-execution/peer_execution/autonomy/tests/test_state_dir.py
environment/program-execution/peer_execution/autonomy/tests/test_state_store.py
environment/program-execution/peer_execution/autonomy/tests/test_worker_lane.py
environment/program-execution/peer_execution/tests/test_dispatch_binding.py
environment/program-execution/peer_execution/tests/test_error_taxonomy.py
environment/program-execution/peer_execution/tests/test_front_door.py
environment/program-execution/peer_execution/tests/test_peer_execution_contracts.py
environment/program-execution/peer_execution/tests/test_receipt_chain.py
environment/program-execution/peer_execution/tests/test_runner_cancellation.py
environment/program-execution/peer_execution/tests/test_subprocess_runner_output.py
environment/program-execution/peer_execution/tests/test_subprocess_runner_termination.py
environment/program-execution/peer_execution/tests/test_validation_command.py
environment/program-execution/peer_execution/tests/test_worktree_observation.py
ops/graphiti/hydration/test_archive_transcript.py
ops/graphiti/hydration/test_hydration.py
ops/graphiti/hydration/test_pickup_restatement.py
ops/scripts/test_pr_gate_attribution.py
ops/scripts/test_python_contract.py
ops/scripts/test_required_contexts_report.py
ops/scripts/test_root_file_protection.py
ops/scripts/test_workspace_clean.py
ops/scripts/tests/test_bootstrap_diagnostic_contract.py
ops/scripts/tests/test_bootstrap_invariants.py
ops/scripts/tests/test_capability_plane_counts_degraded.py
ops/scripts/tests/test_check_rules_standard.py
ops/scripts/tests/test_classify_hydrate_state.py
ops/scripts/tests/test_claude_projection.py
ops/scripts/tests/test_compose_issue_body.py
ops/scripts/tests/test_compose_pr_body.py
ops/scripts/tests/test_compose_pr_intent_drift.py
ops/scripts/tests/test_compose_pr_reviewer_intent.py
ops/scripts/tests/test_cursor_shared_bootstrap_edge.py
ops/scripts/tests/test_fixture_wrapper_reentry_guard.py
ops/scripts/tests/test_governance_refresh_receipt.py
ops/scripts/tests/test_governance_self_check_adr_gate.py
ops/scripts/tests/test_l9_analysis_governance.py
ops/scripts/tests/test_merge_driver_generated.py *
ops/scripts/tests/test_org_dotgithub.py
ops/scripts/tests/test_pr_overlap_check.py
ops/scripts/tests/test_pr_threads.py
ops/scripts/tests/test_probe_network_posture.py
ops/scripts/tests/test_project_llm_rules.py
ops/scripts/tests/test_reconcile_claude_commands.py
ops/scripts/tests/test_reconcile_rule_adapters_ownership.py
ops/scripts/tests/test_reconcile_skills_ownership.py
ops/scripts/tests/test_resolve_stack_tip.py
ops/scripts/tests/test_rule_frontmatter.py
ops/scripts/tests/test_run_skill_self_tests.py
ops/scripts/tests/test_runtime_readiness_receipt.py
ops/scripts/tests/test_select_pr_pytest_paths.py
ops/scripts/tests/test_session_git_excludes.py
ops/scripts/tests/test_session_start_runtime_report.py
ops/scripts/tests/test_stack_pr.py
ops/scripts/tests/test_sync_org_pr_template.py
ops/scripts/tests/test_user_scope_settings.py
ops/scripts/tests/test_validate_gh_package_deps.py
ops/scripts/tests/test_validate_governance_contract_surface.py
ops/scripts/tests/test_validate_legacy_doctrine_residue.py *
ops/scripts/tests/test_validate_workflow_action_pins.py
ops/secrets/_archived/capability-broker/tests/test_broker_mcp_facade.py
ops/secrets/_archived/capability-broker/tests/test_probe_broker_readiness.py
ops/secrets/test_aws_cli_preflight.py
ops/secrets/test_aws_secrets.py
ops/secrets/test_capability_exit_codes.py
ops/secrets/test_capability_hosts.py
ops/secrets/test_session_start_secrets.py
ops/ui-operator/test_ui_operator.py
skills/_archived/l9-cli-optimization/scripts/self_test.py *
skills/_archived/l9-idea-foundry/scripts/self_test.py
skills/_archived/l9-idea-foundry/scripts/test_factory_qualification.py
skills/_archived/l9-pe-campaign-activate/scripts/test_compile_activation_files.py
skills/_archived/l9-pe-campaign-activate/scripts/test_compile_brief.py
skills/_archived/l9-pe-campaign-activate/scripts/test_skill_contract.py *
skills/_archived/l9-pe-nuggets/scripts/test_extract_nuggets.py
skills/l9-audit-plans/scripts/self_test.py
skills/l9-claude-coding-contract-compiler/scripts/test_target_validation.py
skills/l9-code-maintenance/scripts/self_test.py
skills/l9-coding-agent/tests/test_coding_agent_canonical_binding.py
skills/l9-dag-authoring/scripts/self_test.py
skills/l9-dag-authoring/tests/test_skill.py
skills/l9-git-work-preserve/scripts/pack_self_test.py
skills/l9-idea-execute/scripts/self_test.py
skills/l9-intelligence-harvest/scripts/self_test.py
skills/l9-intelligence-harvest/tests/test_acceptance_boundaries.py *
skills/l9-intelligence-harvest/tests/test_evidence_closure.py
skills/l9-intelligence-harvest/tests/test_harvested_invariants.py
skills/l9-intelligence-harvest/tests/test_portability_authority.py
skills/l9-intelligence-harvest/tests/test_qualification.py
skills/l9-intelligence-harvest/tests/test_ranking.py
skills/l9-intelligence-harvest/tests/test_security_and_activation.py
skills/l9-intelligence-harvest/tests/test_source_acquisition.py
skills/l9-issue-remediation/scripts/self_test.py
skills/l9-pipeline-audit/scripts/audit_plans_self_test.py
skills/l9-pipeline-audit/scripts/self_test.py
skills/l9-pipeline-audit/scripts/shelf_plans_self_test.py *
skills/l9-plan-simple/scripts/self_test.py
skills/l9-plan/scripts/self_test.py
skills/l9-pr-audit/scripts/self_test.py
skills/l9-pr-digest/scripts/self_test.py
skills/l9-pr-remediation/scripts/self_test.py
skills/l9-repo-sync/scripts/self_test.py
skills/l9-repository-renovation/scripts/self_test.py
skills/l9-skill-compiler/tests/test_topology_cli.py
skills/l9-skill-compiler/tests/test_topology_decision.py
skills/l9-strategic-plan/scripts/test_evaluate_behavior.py
skills/l9-strategic-plan/scripts/test_policy.py
skills/l9-strategic-plan/scripts/test_sv_assessment.py
skills/l9-strategic-plan/scripts/test_sv_binding.py
skills/l9-strategic-plan/scripts/test_sv_compare.py
skills/l9-strategic-plan/scripts/test_validate_working_plan.py
skills/l9-structured-reasoning/scripts/self_test.py
skills/l9-update-agent-docs/scripts/self_test.py
skills/l9-update-agent-docs/tests/test_adr_compile.py
skills/l9-update-agent-docs/tests/test_consumer_contracts.py
skills/l9-update-agent-docs/tests/test_filetree.py
skills/l9-update-agent-docs/tests/test_module_readmes.py
skills/l9-update-agent-docs/tests/test_operational_surfaces.py
skills/l9-update-agent-docs/tests/test_pyproject_analyzer.py
skills/l9-update-agent-docs/tests/test_readme_evidence.py
skills/l9-update-agent-docs/tests/test_readme_plan.py
skills/l9-update-agent-docs/tests/test_readme_renderers.py
skills/l9-update-agent-docs/tests/test_readme_targets.py
skills/l9-update-agent-docs/tests/test_repo_docs.py
skills/l9-update-agent-docs/tests/test_signal_ledger.py
skills/l9-update-agent-docs/tests/test_source_evidence_quality.py
skills/l9-update-agent-docs/tests/test_surface_contract_analyzers.py
skills/l9-violations/tests/test_check_register.py
skills/l9-wire-into-repo/scripts/self_test.py
skills/l9-ynp/scripts/self_test.py *
tests/adapters/claude_code/test_capability_friction_contract.py
tests/adapters/claude_code/test_l9_hook_exec_guard.py
tests/adapters/claude_code/test_single_owner_capability_planes.py *
tests/commands/test_gmp_slash_contract.py
tests/contracts/test_rules_contract_compiler.py
tests/github_workflows/test_branch_hygiene_squash_merged.py
tests/github_workflows/test_codeql_reusable_detect.py
tests/ops/ci_parity/test_findings.py
tests/ops/ci_parity/test_fixtures.py
tests/ops/ci_parity/test_manifest_install.py
tests/ops/ci_parity/test_run.py
tests/ops/hooks/test_before_shell_execution_gate.py
tests/ops/hooks/test_plan_memory_prefetch.py
tests/ops/hooks/test_pr_publish_memory_write.py
tests/ops/hooks/test_session_start_close_gap.py
tests/ops/hooks/test_session_start_memory_binding.py
tests/ops/hooks/test_subagent_prefetch_close.py
tests/ops/lib/test_safe_https.py
tests/ops/reports/test_handoff_delivery.py
tests/ops/reports/test_no_live_delivery_guard.py
tests/ops/reports/test_publish.py
tests/ops/test_authority_drift_detection.py
tests/ops/test_precommit_hash_pack_exclude.py *
tests/ops/test_precommit_helm_yaml_exclude.py *
tests/ops/test_precommit_markdown_hardbreak.py *
tests/scripts/test_generate_subsystem_readmes.py
tests/skills/l9_global_architect/test_architecture_intelligence_binding.py
tests/skills/l9_global_architect/test_validate_product_architecture_decision.py
tests/skills/l9_global_architect/test_validate_runtime_alignment.py
tests/skills/l9_issue_remediation/test_post_issue_comment.py
tests/skills/l9_plan/test_plan_kernel_either_or.py
tests/skills/l9_plan_simple/test_plan_pipeline.py
tests/skills/l9_plan_simple/test_receipt_outside_governance.py
tests/skills/l9_plan_simple/test_renderer_fill.py
tests/skills/l9_plan_simple/test_section_receipt.py
tests/skills/l9_pr_integration_testing/test_runner_contract.py
tests/skills/l9_pr_integration_testing/test_scratch_git_isolation.py
tests/skills/l9_pr_remediation/test_ingest_signals_rest.py
tests/skills/l9_pr_remediation/test_protocol.py
tests/skills/l9_pr_remediation/test_reply_threads_transport.py
tests/skills/l9_release_publication/test_release_publication.py
tests/skills/test_l9_plan_campaign_source.py
tests/skills/test_l9_plan_simple_embedded.py
tests/skills/test_l9_repo_sync.py
tests/tools/authority/test_produce_binding_bundle.py *
tests/workflows/test_dag_authoring_alignment.py
tests/workflows/test_dags_discovery_boundary.py
tests/workflows/test_gmp_executor_authorized.py
tests/workflows/test_gmp_executor_todos.py
tests/workflows/test_intelligence_harvest_dag.py
tests/workflows/test_intelligence_harvest_langgraph.py
tests/workflows/test_langgraph_durable_resume.py
tests/workflows/test_migrate_executor_safety.py
tests/workflows/test_plan_simple_build_dag.py
tests/workflows/test_pr_train_dag.py
tests/workflows/test_runner_no_shell.py
tests/workflows/test_runner_validation.py
workflows/dags/test_pipeline_dag.py
```

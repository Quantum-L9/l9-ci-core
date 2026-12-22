# l9-ci-core repository-owned Make implementation.
#
# REPOSITORY-OWNED: hand-maintained, never generated, never rewritten by the
# repository-execution reconcile. The root Makefile is the generated make-v1
# facade; it routes setup / validate / check / test to the repo-* leaves below.
#
# Only the four repo-* leaves are the portable organization ABI. Everything
# after them is Core-local convenience. This file implements no organization
# governance and no publication: those belong to Cursor-Governance and are
# neither implemented nor proxied here.
PYTHON ?= python3
L9_REPO := $(PYTHON) -m tools.l9_repo --workspace "$(CURDIR)"

.PHONY: \
	repo-setup \
	repo-validate \
	repo-check \
	repo-test \
	test-deep \
	lint \
	doctor \
	clean \
	status \
	change-policy \
	agent-check \
	core-validate \
	reconcile \
	attest-control-plane \
	check-release-writers

# ---------------------------------------------------------------------------
# Portable make-v1 ABI: Core self-hosts through these four leaves.
# ---------------------------------------------------------------------------
repo-setup: ## Install Core's pinned gate toolchain
	@$(PYTHON) -m pip install -r requirements-ci.txt
	@$(PYTHON) -m pip install -r requirements-repo-runtime.txt

repo-validate: ## Contract, facade, Repo.mk ABI, manifest, authority wiring, workflow integrity
	@$(L9_REPO) validate
	@$(L9_REPO) core-validate
	@$(PYTHON) tools/check_workflow_integrity.py

# Resolve ruff and mypy through the interpreter, never PATH, and assert the
# resolved versions against toolchain-lock.json before either runs.
repo-check: ## Toolchain conformance, ruff check, ruff format --check, mypy
	@$(PYTHON) tools/check_toolchain_versions.py
	@$(PYTHON) -m ruff check .
	@$(PYTHON) -m ruff format --check .
	@$(PYTHON) -m mypy

# Auditor and security regression modules that must run in the required check
# (.l9/org-runtime-contract.yaml entrypoint.required_check.name; it runs
# `make test`, so repo-test below). The merge policy's ready-check reads this
# name in Repo.mk to decide that an audit test is collected by a required
# check (AUDIT_TEST_UNCOLLECTED). Core has no repo-test-fast target: every
# entry here is also listed literally in REPO_TEST_MODULES, which is what
# actually runs them, and tests/repo_execution/test_core_self_hosting.py
# (RequiredAuditCollectionTests) fails if one is not. Keep entries literal
# files; never remove one to save time.
REPO_TEST_FAST_PATHS := \
	tests/workflows/test_binding_converge_cli_args.py \
	tests/workflows/test_binding_converge_toolchain.py \
	tests/workflows/test_core_checkout_repository.py \
	tests/workflows/test_pr_expense_guard.py \
	tests/workflows/test_pr_expense_guard_audit.py \
	tests/workflows/test_pr_expense_guard_node.py \
	tests/workflows/test_pr_expense_guard_nested.py \
	tests/publication/test_render_publication.py \
	tests/workflows/test_org_nightly_dispatch.py \
	tests/workflows/test_org_ci_verification_venv.py \
	tests/workflows/test_pip_audit_specimen_verdict.py \
	tests/release_engine/test_build_phases.py \
	tests/actions/test_f001_selection_catalog_omission.py

# Explicit PR subset from the frozen census. Not unittest discover. The recipe
# fails if any listed path is missing or if collection is zero. The full suite
# is the Core-local test-deep target.
REPO_TEST_MODULES := \
	tests/actions/test_aggregate_required_instances.py \
	tests/actions/test_run_supply_chain.py \
	tests/actions/test_plan_required_instances.py \
	tests/actions/test_repository_verification_conflict_markers.py \
	tests/actions/test_repository_verification_contract_removed.py \
	tests/governance/test_ci_runtime_invariants.py \
	tests/governance/test_core_toolchain_alignment.py \
	tests/governance/test_dependabot_core_owned_tools.py \
	tests/repo_execution/test_boundary.py \
	tests/repo_execution/test_contract.py \
	tests/repo_execution/test_contract_admission.py \
	tests/repo_execution/test_core_policy.py \
	tests/repo_execution/test_core_runtime.py \
	tests/repo_execution/test_core_self_hosting.py \
	tests/repo_execution/test_facade.py \
	tests/repo_execution/test_inherited_config.py \
	tests/repo_execution/test_legacy_v1.py \
	tests/repo_execution/test_repo_mk.py \
	tests/repo_execution/test_stamp.py \
	tests/repo_execution/test_documentation_scope.py \
	tests/repo_execution/test_format_exclude.py \
	tests/settings_engine/test_settings_requirements.py \
	tests/workflows/test_org_ci_security_checks.py \
	tests/workflows/test_org_ci_hygiene_checks.py \
	tests/test_unittest_collectability.py \
	tests/tools/test_advance_core_action_pins.py \
	tests/tools/test_audit_core_toolchain.py \
	tests/tools/test_check_core_pin_ancestry.py \
	tests/tools/test_check_toolchain_versions.py \
	tests/tools/test_render_sdk_pins.py \
	tests/provisioning/test_sdk_admit_342f80b.py \
	tests/provisioning/test_sdk_admit_2b5e8bd.py \
	tests/provisioning/test_sdk_admit_0ce94d7.py \
	tests/provisioning/test_sdk_admit_02f6c83.py \
	tests/provisioning/test_sdk_admit_2fe8ed2.py \
	tests/provisioning/test_sdk_admit_8d866bc.py \
	tests/tools/test_check_workflow_integrity.py \
	tests/tools/test_manifest_integrity.py \
	tests/tools/test_nightly_sink.py \
	tests/tools/test_leg_evidence.py \
	tests/tools/test_nightly_shadow.py \
	tests/tools/test_ci_execution_report.py \
	tests/tools/test_scope_shadow_mismatch.py \
	tests/tools/test_shadow_mismatch.py \
	tests/tools/test_shadow_mismatch_budget.py \
	tests/tools/test_project_required_repositories.py \
	tests/tools/test_tool_ownership.py \
	tests/workflows/test_merge_queue_triggers.py \
	tests/workflows/test_required_check_name.py \
	tests/workflows/test_nightly_apply.py \
	tests/tools/test_pr_test_scope.py \
	tests/tools/test_pr_test_scope_collection.py \
	tests/actions/test_repository_verification_test_scope.py \
	tests/actions/test_repository_verification_test_phase_nightly.py \
	tests/actions/test_repository_verification_pr_merge_base.py \
	tests/actions/test_f001_selection_catalog_omission.py \
	tests/actions/test_repository_verification_receipt_report.py \
	tests/actions/test_repository_verification_unittest_report.py \
	tests/actions/test_repository_verification_node_test_report.py \
	tests/tools/test_analyze_receipt.py \
	tests/tools/test_receipt_completeness.py \
	tests/workflows/test_analyze_receipt_workflow.py \
	tests/tools/test_receipt_reuse.py \
	tests/workflows/test_org_ci_receipt_reuse.py \
	tests/actions/test_repository_verification_reuse_delta.py \
	tests/workflows/test_nightly_full_suite.py \
	tests/workflows/test_org_ci_toolchain_drift_report.py \
	tests/workflows/test_signal_law_conformance.py \
	tests/workflows/test_signal_law_failures.py \
	tests/workflows/test_central_semgrep_required_instances.py \
	tests/workflows/test_org_ci_biome_job.py \
	tests/workflows/test_org_ci_codeql_job.py \
	tests/workflows/test_org_ci_codeql_dependabot.py \
	tests/workflows/test_org_ci_actionlint_job.py \
	tests/workflows/test_pr_class.py \
	tests/workflows/test_pr_class_readers.py \
	tests/workflows/test_instance_runner_scan_root_paths.py \
	tests/workflows/test_security_consumer_scope.py \
	tests/workflows/test_gitleaks_core_rules.py \
	tests/workflows/test_nightly_gitleaks_scope.py \
	tests/workflows/test_security_pip_audit_lockset.py \
	tests/workflows/test_assurance_shadow_observations.py \
	tests/workflows/test_blocking_check_classification.py \
	tests/workflows/test_security_scan_outcomes.py \
	tests/workflows/test_pr_expense_guard.py \
	tests/workflows/test_pr_expense_guard_audit.py \
	tests/workflows/test_pr_expense_guard_node.py \
	tests/workflows/test_pr_expense_guard_nested.py \
	tests/publication/test_render_publication.py \
	tests/workflows/test_org_nightly_dispatch.py \
	tests/workflows/test_binding_converge_cli_args.py \
	tests/workflows/test_binding_converge_toolchain.py \
	tests/workflows/test_binding_converge_trust.py \
	tests/workflows/test_core_checkout_repository.py \
	tests/workflows/test_org_ci_verification_venv.py \
	tests/workflows/test_pip_audit_specimen_verdict.py \
	tests/actions/test_resolve_service_tier.py \
	tests/tools/test_audit_replay.py \
	tests/repo_execution/test_service_tier_leaf.py \
	tests/tools/test_pr_class_promotion.py \
	tests/governance/test_semgrep_policy_sdk_key_mirror.py \
	tests/release_engine/test_build_phases.py \
	tests/release_engine/test_release_test_receipt.py \
	tests/campaigns/test_ccvc_l0_inventory_contract.py \
	tests/campaigns/test_ccvc_l5_ruff_owner.py

# The interpreter command that runs the subset. self-ci.yml's Repository
# contract job sets it to `python -m coverage run --parallel-mode -m unittest`
# so Core's Sonar analysis gets coverage from this same run (.coveragerc); the
# default runs the suite exactly as before.
REPO_TEST_RUNNER ?= $(PYTHON) -m unittest

repo-test: ## Run the explicit PR unittest subset
	@for module in $(REPO_TEST_MODULES); do \
		test -f "$$module" || { printf 'repo-test: missing %s\n' "$$module" >&2; exit 1; }; \
	done
	@$(PYTHON) -c 'import os, sys, unittest; mods = sys.argv[1:]; names = [m[:-3].replace(os.sep, ".") if m.endswith(".py") else m for m in mods]; count = unittest.defaultTestLoader.loadTestsFromNames(names).countTestCases(); sys.exit(0 if count else "repo-test: collection is zero")' $(REPO_TEST_MODULES)
	@$(REPO_TEST_RUNNER) --verbose $(REPO_TEST_MODULES)

# ---------------------------------------------------------------------------
# Core-local operations. Not part of the portable ABI.
# ---------------------------------------------------------------------------
test-deep: ## Full unittest discover over tests/
	@$(PYTHON) -m unittest discover --start-directory tests --pattern 'test_*.py' --verbose

lint: repo-check ## Alias of the static-check leaf

doctor: ## Verify local repository-execution tooling
	@$(L9_REPO) doctor

clean: ## Remove configured disposable outputs
	@$(L9_REPO) clean

status: ## Report local repository state
	@$(L9_REPO) status

change-policy: ## Show Core change-policy obligations
	@$(L9_REPO) change-policy

agent-check: ## Run Core evidence-bearing completion checks
	@$(L9_REPO) agent-check

core-validate: ## Core-local structural validation only
	@$(L9_REPO) core-validate

reconcile: ## Regenerate the root Makefile from the released make-v1 facade
	@$(L9_REPO) reconcile

attest-control-plane: ## Attest the live GitHub control plane (read-only)
	@$(PYTHON) tools/verify_control_plane.py

check-release-writers: ## Validate release-writer namespace uniqueness
	@$(PYTHON) tools/check_release_writers.py

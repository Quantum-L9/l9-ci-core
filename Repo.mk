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
	test-unit \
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

# Auditor and security regression modules that must run on every Core pull
# request. `make test` (repo-test below) runs them, in self-ci.yml's Repository
# contract job; the organization's check runs no test phase on a pull request
# (docs/test-phase-nightly.md). The merge policy's ready-check reads this name
# in Repo.mk to decide that an audit test is collected (AUDIT_TEST_UNCOLLECTED).
# Every entry is also listed literally in REPO_TEST_MODULES
# (tests/pr-modules.mk), which is what actually runs it, and
# tests/repo_execution/test_core_self_hosting.py (RequiredAuditCollectionTests)
# fails if one is not. Keep entries literal files; never remove one to save time.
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

# Every test module Core runs on a pull request, each in one of two lanes:
# REPO_TEST_MODULES (`make test`) and UNIT_TEST_MODULES (`make test-unit`).
# Generated: tools/render_test_modules.py. The full discover is test-deep.
include tests/pr-modules.mk

# The interpreter command that runs either subset. self-ci.yml's two test
# jobs set it to `python -m coverage run --parallel-mode -m unittest`
# so Core's Sonar analysis gets coverage from these same runs (.coveragerc); the
# default runs the suite exactly as before.
REPO_TEST_RUNNER ?= $(PYTHON) -m unittest

# self-ci.yml gives a lane's selected modules on the command line. make would pass
# that to every make a test starts (MAKEFLAGS), and those read the committed lists.
MAKEOVERRIDES :=

repo-test: ## Run the explicit PR unittest subset
	@for module in $(REPO_TEST_MODULES); do \
		test -f "$$module" || { printf 'repo-test: missing %s\n' "$$module" >&2; exit 1; }; \
	done
	@$(PYTHON) -c 'import os, sys, unittest; mods = sys.argv[1:]; names = [m[:-3].replace(os.sep, ".") if m.endswith(".py") else m for m in mods]; count = unittest.defaultTestLoader.loadTestsFromNames(names).countTestCases(); sys.exit(0 if count else "repo-test: collection is zero")' $(REPO_TEST_MODULES)
	@$(REPO_TEST_RUNNER) --verbose $(REPO_TEST_MODULES)

# No $(call ...) here: the pull-request expense judge cannot read one.
test-unit: ## Run the other PR unittest subset (self-ci.yml's Unit tests job)
	@for module in $(UNIT_TEST_MODULES); do \
		test -f "$$module" || { printf 'test-unit: missing %s\n' "$$module" >&2; exit 1; }; \
	done
	@$(PYTHON) -c 'import os, sys, unittest; mods = sys.argv[1:]; names = [m[:-3].replace(os.sep, ".") if m.endswith(".py") else m for m in mods]; count = unittest.defaultTestLoader.loadTestsFromNames(names).countTestCases(); sys.exit(0 if count else "test-unit: collection is zero")' $(UNIT_TEST_MODULES)
	@$(REPO_TEST_RUNNER) --verbose $(UNIT_TEST_MODULES)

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

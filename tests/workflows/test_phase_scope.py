from __future__ import annotations

import ast
import re
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"

# GitHub loads a workflow from either spelling (AGENTS.md §12), so the
# inventory and the retirement checks read both.
WORKFLOW_SUFFIXES = ("*.yml", "*.yaml")

# Retired on 2026-10-22 (AGENTS.md §15): the v1 reusable kernels and the
# consumer-concept ratchet. SHA-pinned external callers keep resolving the
# revision they pinned; nothing on main may reference these names again.
RETIRED_WORKFLOWS = {
    "pr-pipeline.yml",
    "pre-commit-ci.yml",
    "nightly.yml",
    "release-publish.yml",
    "trio-governance.yml",
    "scorecard.yml",
    "sbom.yml",
    "baseline-ratchet.yml",
}

# Copy-first distribution trees retired with them.
RETIRED_TREES = (
    "presets/python",
    "presets/typescript/.github",
    "starter-workflows",
    "docs/templates",
    "skills/l9-ci-activation",
    "skills/l9-ci-activation-typescript",
    ".github/governance",
)


EXPECTED_WORKFLOWS = {
    "self-ci.yml",
    "sdk-contract-check.yml",
    "normalize-semgrep-report.yml",
    "analyze-semgrep.yml",
    "central-semgrep.yml",
    "governance-ci.yml",
    "profile-normalize-semgrep.yml",
    "publish-analysis.yml",
    "publish-sarif.yml",
    "release-validation.yml",
    # Manual dispatch on main only: runs the exact-release namespace's one
    # authorized writer, docs/release/tag-and-release.sh, on a GitHub runner
    # (AGENTS.md section 92). It writes no ref of its own.
    "release-tag.yml",
    "self-analysis.yml",
    "self-security.yml",
    # Core's own supply-chain lane and the dogfood of run-supply-chain:
    # nightly, dispatch, and pull requests that change a dependency file.
    # Not a required check (docs/supply-chain.md).
    "self-supply-chain.yml",
    # Core's pinned toolchain (install-consumer-ci/toolchain-lock.json) audited
    # with pip-audit: on pull requests and merge groups that change it (a
    # finding blocks), nightly and by dispatch regardless.
    "self-toolchain-audit.yml",
    # Core-only SonarQube Cloud analysis. Not an organization gate and not a
    # required status check.
    "self-sonar.yml",
    "security.yml",
    # Core-hosted release runner: releases every registry member that declares
    # .l9/release.json (daily schedule + one-repository dispatch). Never part
    # of the org-CI required workflow (docs/RELEASING.md).
    # Core-hosted binding convergence: resolves every declared consumer edge
    # against its producer's channel head and opens the pull request drift
    # requires (.l9/bindings.schema.json, tools/l9_bindings). Scheduled by the
    # factory with the repo-birth App, like release-runner.yml.
    "binding-converge.yml",
    "release-runner.yml",
    # Core-hosted remediation items: one issue per failed job of a completed
    # nightly or scheduled run, closed by the next green run of the same job
    # (tools/remediation_items.py, docs/remediation-items.md).
    "nightly-remediation-items.yml",
    # Core-hosted GitHub settings runner: plans (and, only on an explicit
    # dry-run=false dispatch, applies) the settings Quantum-L9/.github declares
    # under settings/. Scheduled by the factory with the repo-birth App, like
    # release-runner.yml. Never part of the org-CI required workflow.
    "settings-runner.yml",
    # CI-CLASS shadow mismatch counter (SHADOW-MISMATCH-COUNTER): scheduled,
    # reads shadow runs back and publishes one count issue. Never part of the
    # org-CI required workflow; it changes no class and no mode.
    "shadow-mismatch.yml",
    # Pull-request receipt shadow (CONNECT-INTELLIGENCE WP4,
    # docs/nightly-full-suite.md § Pull-request receipt):
    # manual dispatch only; evaluates one earlier org-ci.yml run's Analyze
    # receipt with the nightly shadow's tools. Advisory, never part of the
    # org-CI required workflow, and it runs no repository phase.
    "pr-receipt-shadow.yml",
    # CORE-SAFECHECKOUT consumer fixture: workflow_call only and never called.
    # It is the shape CodeQL actions/untrusted-checkout flagged in consumers,
    # checked out through trusted-checkout, so Core's own CodeQL actions scan
    # of it is the evidence that the shape is clean
    # (tests/actions/test_trusted_checkout.py).
    "trusted-checkout-consumer-fixture.yml",
    # Central organization required-workflow source. GitHub org
    # rulesets target repositories and require this workflow directly;
    # consumers do not copy an L9 workflow or governance pack.
    "org-ci.yml",
    # Push caller. Its job is not the required check; it calls org-ci.yml
    # only on the repository's default branch.
    "org-ci-default-branch-push.yml",
    # Core's promotion canary: generated from org-ci.yml's analyze job by
    # tools/promotion_canary.py; runs a Core pull request's org-ci revision
    # against the main heads in .l9/promotion-canary.json (AGENTS.md §40).
    "promotion-canary.yml",
    # The canary's reuse shadow (docs/canary-reuse.md): workflow_run on
    # promotion-canary.yml, records what a pull request's own earlier legs
    # would have saved. Read-only, Core-only, never a check.
    "canary-reuse-shadow.yml",
    # The push reuse shadow (docs/receipt-reuse.md § Push reuse shadow):
    # workflow_run on self-ci.yml and self-analysis.yml push runs, records
    # whether the push equals its merged pull request's proven tree.
    # Read-only, Core-only, never a check; it skips nothing.
    "push-reuse-shadow.yml",
    # The nightly findings sink (X4): generated from org-ci.yml's analyze job
    # by tools/nightly_sink.py; scans each declared repository's main as a
    # nightly event and publishes to its code scanning and one rolling issue.
    "nightly-sink.yml",
    # The nightly full suite (docs/nightly-full-suite.md): each declared repository's main
    # head verified as a `schedule` event, so its whole `test` phase runs.
    "nightly-full-suite.yml",
    # Read-only attestation of the live GitHub control plane against
    # .l9/release-plane.yaml (organization required-workflow binding,
    # Core main protection, immutable releases). Core-only governance
    # assurance: no governed repository runs it.
    "control-plane-attestation.yml",
    # Full unittest discovery for Core main, daily at 07:17 UTC and by
    # manual dispatch. Not a pull-request check. The stem is nightly-deep;
    # the retired stem nightly stays rejected below.
    "nightly-deep.yml",
    # Fleet timer at the same 07:17 UTC cron: plans, then applies (dispatches
    # changed repositories' admitted deep entrypoints with an App token,
    # docs/nightly-deep-consumer-contract.md "Opening apply"). It never runs a suite itself. The retired stem nightly
    # stays rejected.
    "org-nightly-dispatch.yml",
    "org-python-lint.yml",
    # Resolver feedback for a failed nightly findings sink run
    # (docs/specs/CORE-FEEDBACK-TRIGGER-WRITE.md): workflow_run on
    # nightly-sink.yml, failure only, calls the Resolver's reusable
    # resolver-feedback.yml. Core-only; no workflow_call trigger, never a
    # required check.
    "core-nightly-feedback.yml",
    # Pull-request failure harvest (docs/pr-failure-harvest.md, AGENTS.md §103):
    # schedule and dispatch only; lists failed pull-request runs of the nightly
    # set and calls the Resolver's feedback workflow build-only. Record only:
    # nothing is forwarded, nothing listens for it, never a required check.
    "pr-failure-harvest.yml",
}


def workflow_inventory(directory: Path) -> set[str]:
    return {
        path.name for pattern in WORKFLOW_SUFFIXES for path in directory.glob(pattern)
    }


def retired_workflows_present(names: set[str]) -> set[str]:
    retired_stems = {Path(name).stem for name in RETIRED_WORKFLOWS}
    return {name for name in names if Path(name).stem in retired_stems}


class PhaseScopeTests(unittest.TestCase):
    def test_workflow_inventory_is_exact(self) -> None:
        self.assertEqual(EXPECTED_WORKFLOWS, workflow_inventory(WORKFLOWS))

    def test_retired_workflows_do_not_return(self) -> None:
        self.assertEqual(
            set(), retired_workflows_present(workflow_inventory(WORKFLOWS))
        )

    def test_yaml_suffix_cannot_bypass_inventory_or_retirement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workflows = Path(tmp)
            for name in EXPECTED_WORKFLOWS:
                (workflows / name).write_text("")
            (workflows / "unexpected.yaml").write_text("")
            (workflows / "nightly.yaml").write_text("")

            inventory = workflow_inventory(workflows)

            self.assertEqual(
                {"unexpected.yaml", "nightly.yaml"}, inventory - EXPECTED_WORKFLOWS
            )
            self.assertNotEqual(EXPECTED_WORKFLOWS, inventory)
            self.assertEqual({"nightly.yaml"}, retired_workflows_present(inventory))

    def test_retired_copy_first_trees_do_not_return(self) -> None:
        for relative in RETIRED_TREES:
            with self.subTest(tree=relative):
                self.assertFalse((ROOT / relative).exists(), f"{relative} is retired")

    def test_phase_4_actions_exist(self) -> None:
        required = {
            "render-publication",
            "publish-check",
            "validate-release",
            "resolve-consumer-metadata",
        }
        actual = {
            path.name for path in (ROOT / ".github/actions").iterdir() if path.is_dir()
        }
        self.assertTrue(required.issubset(actual))


# CORE-FEEDBACK-TRIGGER-WRITE (docs/specs/CORE-FEEDBACK-TRIGGER-WRITE.md): the
# listener fires only on a completed "Nightly findings sink (Core)" run, calls
# the Resolver's reusable feedback workflow only when that run failed, holds
# exactly contents: read and actions: read, pins the Resolver workflow to a
# full commit SHA and passes the two feedback secrets by name. It has no
# workflow_call, so no consumer can call it.
LISTENER = WORKFLOWS / "core-nightly-feedback.yml"
SINK = WORKFLOWS / "nightly-sink.yml"
SINK_NAME = "Nightly findings sink (Core)"
RESOLVER_WORKFLOW = (
    "Quantum-L9/l9-ci-debt-resolver/.github/workflows/resolver-feedback.yml"
)
# CI-MESH: the pinned SHA is moved by Core's binding engine (Core's own
# .l9/bindings.yaml `resolver-feedback`, class workflow-ref), together with the
# `resolver_revision` input the call passes, so no literal is held here: the
# tests hold the shape (a full SHA, and the pair equal) instead.
RESOLVER_INPUT = "resolver_revision"
FAILURE_GATE = "github.event.workflow_run.conclusion == 'failure'"
SECRETS = ("L9_FEEDBACK_TOKEN", "L9_FEEDBACK_PSEUDONYM_KEY")
# Requirement 2 (master ruling FW-M6): a failed sink run fires feedback only
# when it was started by `schedule` or `workflow_dispatch`.
SINK_EVENT_GATES = {
    f"{FAILURE_GATE} && (github.event.workflow_run.event == '{first}' || "
    f"github.event.workflow_run.event == '{second}')"
    for first, second in (
        ("schedule", "workflow_dispatch"),
        ("workflow_dispatch", "schedule"),
    )
}


def is_sink_event_gate(condition: object) -> bool:
    """True only for the exact requirement-2 gate, whitespace-normalised."""
    return " ".join(str(condition).split()) in SINK_EVENT_GATES


FULL_SUITE = WORKFLOWS / "nightly-full-suite.yml"
FULL_SUITE_NAME = "Nightly full suite (Core)"
GATE_TERMS = {
    "github.event.workflow_run.conclusion": "conclusion",
    "github.event.workflow_run.event": "event",
}


def evaluate_gate(condition: str, *, conclusion: str, event: str) -> bool:
    """Evaluate a workflow_run `if:` of ==, &&, || and parentheses.

    Any other construct fails the test rather than being guessed at: the
    expression is rewritten to Python and only boolean operators, == and string
    constants are accepted by the AST walk.
    """
    text = " ".join(condition.split())
    for term, name in GATE_TERMS.items():
        text = text.replace(term, name)
    text = text.replace("&&", " and ").replace("||", " or ")
    values = {"conclusion": conclusion, "event": event}

    def walk(node: ast.AST) -> object:
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
            return all(walk(value) for value in node.values)
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            return any(walk(value) for value in node.values)
        if (
            isinstance(node, ast.Compare)
            and len(node.ops) == 1
            and isinstance(node.ops[0], ast.Eq)
        ):
            return walk(node.left) == walk(node.comparators[0])
        if isinstance(node, ast.Name) and node.id in values:
            return values[node.id]
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        raise AssertionError(f"unsupported construct in gate: {ast.dump(node)}")

    return bool(walk(ast.parse(text, mode="eval")))


def load(path: Path) -> dict[object, object]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), path
    return data


def triggers(workflow: dict[object, object]) -> dict[str, object]:
    # PyYAML reads the bare key `on` as the boolean True.
    found = workflow.get(True, workflow.get("on"))
    assert isinstance(found, dict)
    return found


class CoreNightlyFeedbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assertTrue(LISTENER.is_file(), f"{LISTENER.relative_to(ROOT)} is missing")
        self.workflow = load(LISTENER)
        jobs = self.workflow["jobs"]
        assert isinstance(jobs, dict)
        # The first job refuses a run that names a target not proven public
        # (AGENTS.md §111); tests/tools/test_target_visibility.py holds it.
        self.assertEqual(["public_targets", "feedback"], list(jobs))
        self.job = jobs["feedback"]
        assert isinstance(self.job, dict)

    def test_triggers_only_on_completed_nightly_sink_and_full_suite_runs(
        self,
    ) -> None:
        # CICV-M78 2A.3 widened this from the sink alone: a failed nightly
        # full suite reaches the Resolver through the same listener and gate.
        self.assertEqual(
            {"workflows": [SINK_NAME, FULL_SUITE_NAME], "types": ["completed"]},
            triggers(self.workflow)["workflow_run"],
        )

    def test_trigger_name_matches_the_nightly_sink_workflow_name(self) -> None:
        self.assertEqual(SINK_NAME, load(SINK)["name"])

    def test_trigger_name_matches_the_nightly_full_suite_workflow_name(self) -> None:
        self.assertEqual(FULL_SUITE_NAME, load(FULL_SUITE)["name"])

    def test_the_full_suite_itself_runs_only_on_schedule_or_dispatch(self) -> None:
        # The gate admits only those two events; the full suite must not be
        # startable any other way, or its failures would never be fed back. A
        # call is a run of the calling repository, under its own event.
        self.assertEqual(
            {*SINK_EVENTS, "workflow_call"}, set(triggers(load(FULL_SUITE)))
        )

    def test_feedback_fires_only_for_a_failed_scheduled_or_dispatched_run(
        self,
    ) -> None:
        # Negative witness (CICV-M95): the job's real `if:` is evaluated for
        # every conclusion and triggering event. A successful or cancelled
        # full-suite run, or one started by any other event, never reaches the
        # Resolver; one listener and one gate serve both workflow names.
        condition = str(self.job["if"])
        for conclusion in ("failure", "success", "cancelled", "skipped", "timed_out"):
            for event in (*sorted(SINK_EVENTS), "pull_request", "push", "merge_group"):
                with self.subTest(conclusion=conclusion, event=event):
                    self.assertEqual(
                        conclusion == "failure" and event in SINK_EVENTS,
                        evaluate_gate(condition, conclusion=conclusion, event=event),
                    )

    def test_calls_resolver_only_on_failed_scheduled_or_dispatched_runs(
        self,
    ) -> None:
        self.assertTrue(is_sink_event_gate(self.job["if"]), self.job["if"])

    def test_gate_check_accepts_the_exact_gate(self) -> None:
        # Known-good: the requirement-2 gate, either event order, any wrapping.
        for good in (
            f"{FAILURE_GATE} && (github.event.workflow_run.event == 'schedule' || "
            "github.event.workflow_run.event == 'workflow_dispatch')",
            f"{FAILURE_GATE} &&\n  (github.event.workflow_run.event == "
            "'workflow_dispatch' ||\n  github.event.workflow_run.event == 'schedule')\n",
        ):
            with self.subTest(condition=good):
                self.assertTrue(is_sink_event_gate(good))

    def test_gate_check_refuses_a_missing_or_widened_event_gate(self) -> None:
        # Known-bad: no event gate, another event allowed, an || that bypasses
        # the conjunction, or the failure gate dropped.
        for bad in (
            FAILURE_GATE,
            f"{FAILURE_GATE} && github.event.workflow_run.event == 'schedule'",
            f"{FAILURE_GATE} && (github.event.workflow_run.event == 'schedule' || "
            "github.event.workflow_run.event == 'pull_request')",
            f"{FAILURE_GATE} && (github.event.workflow_run.event == 'schedule' || "
            "github.event.workflow_run.event == 'workflow_dispatch' || "
            "github.event.workflow_run.event == 'push')",
            f"{FAILURE_GATE} && github.event.workflow_run.event == 'schedule' || "
            "github.event.workflow_run.event == 'workflow_dispatch'",
            f"{FAILURE_GATE} || (github.event.workflow_run.event == 'schedule' || "
            "github.event.workflow_run.event == 'workflow_dispatch')",
            "github.event.workflow_run.event == 'schedule' || "
            "github.event.workflow_run.event == 'workflow_dispatch'",
            f"{FAILURE_GATE} && (github.event.workflow_run.event != 'pull_request')",
        ):
            with self.subTest(condition=bad):
                self.assertFalse(is_sink_event_gate(bad))

    def test_permissions_are_exactly_contents_and_actions_read(self) -> None:
        self.assertEqual(
            {"contents": "read", "actions": "read"}, self.workflow["permissions"]
        )
        self.assertNotIn("permissions", self.job)

    def resolver_sha(self) -> str:
        uses = self.job["uses"]
        workflow, _, sha = uses.rpartition("@")
        self.assertEqual(RESOLVER_WORKFLOW, workflow)
        return sha

    def test_resolver_workflow_is_pinned_to_the_full_sha(self) -> None:
        self.assertRegex(self.resolver_sha(), re.compile(r"^[0-9a-f]{40}$"))
        self.assertRegex(self.job["uses"], re.compile(r"@[0-9a-f]{40}$"))

    def test_the_resolver_runs_the_revision_the_call_pins(self) -> None:
        """The called workflow runs `resolver_revision`; it must be the pin."""
        self.assertEqual(self.resolver_sha(), self.job["with"][RESOLVER_INPUT])

    def test_inputs_bind_the_triggering_run(self) -> None:
        self.assertEqual(
            {
                "run-id": "${{ github.event.workflow_run.id }}",
                "attempt-number": "${{ github.event.workflow_run.run_attempt }}",
                RESOLVER_INPUT: self.resolver_sha(),
                # Says where the failure was seen (docs/pr-failure-harvest.md).
                "include-observed-stage": True,
            },
            self.job["with"],
        )

    def test_secrets_are_passed_explicitly_by_name(self) -> None:
        self.assertEqual(
            {name: f"${{{{ secrets.{name} }}}}" for name in SECRETS},
            self.job["secrets"],
        )

    def test_a_caller_brings_its_own_secrets_and_nothing_else_starts_it(self) -> None:
        # AGENTS.md §113: a called workflow holds only what its caller passes.
        found = triggers(self.workflow)
        self.assertEqual({"workflow_run", "workflow_call"}, set(found))
        self.assertEqual(
            {"secrets": {"L9_FEEDBACK_TOKEN", "L9_FEEDBACK_PSEUDONYM_KEY"}},
            {key: set(value) for key, value in found["workflow_call"].items()},
        )


# Independent audit of PR #477 at d9cb8d21c3ecc519a0fb801dc67b29161a7b3c9a
# (auditor criteria; the producer must not edit, weaken, skip or delete them).
#
# A-1: `workflow_run` matches the triggering workflow by its `name:` only, and
# the run it starts holds this repository's secrets whatever started the
# triggering run. Core is public and forkable, so a pull request can add a
# workflow named "Nightly findings sink (Core)" (or give nightly-sink.yml a
# pull_request trigger); when that run fails, this listener hands its run id to
# the Resolver with L9_FEEDBACK_TOKEN and L9_FEEDBACK_PSEUDONYM_KEY, and the
# Resolver reads that run's job logs and `l9-semgrep-nightly-*` artifacts and
# publishes them to the Intelligence ingress as Core feedback. The real sink
# runs only on `schedule` and `workflow_dispatch`; neither can be caused by a
# fork. The call must be bound to those events, in a conjunction no `||` can
# bypass.
#
# A-2: the listener's header names a test file that must exist.
SINK_EVENTS = {"schedule", "workflow_dispatch"}
EVENT_TERM = re.compile(r"github\.event\.workflow_run\.event\b")
EVENT_EQUALS = re.compile(r"github\.event\.workflow_run\.event\s*==\s*'([^']*)'")
OR_OPERANDS = re.compile(r"([^&|()]+)\|\|(?=([^&|()]+))")


def top_level_or(condition: str) -> bool:
    depth = 0
    for index, char in enumerate(condition):
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth == 0 and condition.startswith("||", index):
            return True
    return False


class CoreNightlyFeedbackAuditTests(unittest.TestCase):
    def test_call_is_bound_to_scheduled_or_dispatched_sink_runs(self) -> None:
        jobs = load(LISTENER)["jobs"]
        assert isinstance(jobs, dict)
        condition = " ".join(str(jobs["feedback"]["if"]).split())
        self.assertIn(FAILURE_GATE, condition)
        self.assertFalse(
            top_level_or(condition),
            f"a top-level || lets a run bypass the conjunction: {condition!r}",
        )
        events = EVENT_EQUALS.findall(condition)
        self.assertTrue(
            events,
            "the Resolver call must require github.event.workflow_run.event to be "
            f"one of {sorted(SINK_EVENTS)}; a pull_request run of a workflow named "
            f"{SINK_NAME!r} otherwise reaches it with the feedback secrets: {condition!r}",
        )
        self.assertLessEqual(set(events), SINK_EVENTS)
        for left, right in OR_OPERANDS.findall(condition):
            self.assertTrue(
                EVENT_EQUALS.fullmatch(left.strip())
                and EVENT_EQUALS.fullmatch(right.strip()),
                f"|| may only join workflow_run.event tests: {condition!r}",
            )
        self.assertEqual(
            len(events),
            len(EVENT_TERM.findall(condition)),
            f"every workflow_run.event reference must be an == test: {condition!r}",
        )

    def test_header_names_only_existing_test_files(self) -> None:
        named = re.findall(r"tests/[\w/.-]+\.py", LISTENER.read_text(encoding="utf-8"))
        self.assertEqual([], [path for path in named if not (ROOT / path).is_file()])


if __name__ == "__main__":
    unittest.main()

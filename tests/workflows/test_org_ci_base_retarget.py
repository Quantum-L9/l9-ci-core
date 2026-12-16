"""Retargeting a pull request's base re-evaluates the required check.

Quantum-L9/Cursor-Governance#956: when a stacked parent merges and its child
pull request is retargeted onto `main`, GitHub emits only `pull_request`
activity type `edited` (with `github.event.changes.base` present). The default
`pull_request` activity types are `opened`, `synchronize` and `reopened`, so
the required check was never evaluated for the new
base.

A title or body edit is deliberately *not* skipped: a job skipped by `if:`
reports Success and does not block merging even when it is a required check,
so a skip would let a title edit post a passing check over a failing one on
the same head SHA. Every `edited` event therefore re-evaluates the same
immutable head SHA.
"""

from __future__ import annotations

import re
import unittest

from tests.workflows.test_org_ci_event_resolution import (
    evaluate_gate,
    load_workflow,
    resolve,
)

DEFAULT_TYPES = {"opened", "synchronize", "reopened"}


class BaseRetargetTriggerTests(unittest.TestCase):
    def pull_request_types(self) -> list[str]:
        trigger = load_workflow()["on"]["pull_request"]
        self.assertIsInstance(trigger, dict, "pull_request must declare types")
        types = trigger["types"]
        self.assertIsInstance(types, list)
        return types

    def gate(self) -> str:
        return " ".join(load_workflow()["jobs"]["analyze"]["if"].split())

    def test_edited_is_declared(self) -> None:
        self.assertIn("edited", self.pull_request_types())

    def test_default_activity_types_are_kept(self) -> None:
        """Declaring `types` replaces GitHub's defaults; none may be lost."""
        self.assertEqual(DEFAULT_TYPES | {"edited"}, set(self.pull_request_types()))
        self.assertEqual(
            len(self.pull_request_types()), len(set(self.pull_request_types()))
        )

    def test_pull_request_carries_no_branch_or_path_filter(self) -> None:
        """Repository and ref targeting stays the organization ruleset's."""
        trigger = load_workflow()["on"]["pull_request"]
        self.assertEqual({"types"}, set(trigger))

    def test_a_base_change_runs_the_analysis(self) -> None:
        self.assertTrue(
            evaluate_gate(
                self.gate(),
                event_name="pull_request",
                ref_name="123/merge",
                inputs_event="",
                default_branch="main",
            )
        )

    def test_a_title_or_body_edit_is_never_skipped(self) -> None:
        """A skip would post Success over a failing required check.

        The gate may not depend on the edit's content: it must not read
        `github.event.action` or `github.event.changes`, so a title edit and
        a base change evaluate identically.
        """
        gate = self.gate()
        self.assertNotIn("github.event.action", gate)
        self.assertNotIn("github.event.changes", gate)
        for step in load_workflow()["jobs"]["analyze"]["steps"]:
            condition = str(step.get("if", ""))
            self.assertNotIn("github.event.changes", condition)
            self.assertNotIn("github.event.action", condition)

    def test_an_edited_event_resolves_to_pr_fast(self) -> None:
        """`edited` is still `pull_request`: same class, same profile."""
        outputs = resolve(event_name="pull_request")
        self.assertIsInstance(outputs, dict)
        assert isinstance(outputs, dict)
        self.assertEqual("pull_request", outputs["event-class"])
        self.assertEqual("pr_fast", outputs["profile"])

    def test_permissions_are_unchanged(self) -> None:
        document = load_workflow()
        self.assertEqual({"contents": "read"}, document["permissions"])
        # Read-only: actions:read is RECEIPT-REUSE's earlier-run lookup (§75).
        self.assertEqual(
            {"contents": "read", "actions": "read"},
            document["jobs"]["analyze"]["permissions"],
        )


# CI-CONCURRENCY (docs/campaigns/ci-core-analyze-01/lanes/CI-CONCURRENCY.md).
REPO = "Quantum-L9/example"
SHA = "0123456789abcdef0123456789abcdef01234567"
PR_GROUP = f"l9-core-{REPO}-pr-408"
LEGACY_GROUP = (
    "l9-core-${{ github.repository }}-${{ github.sha }}-${{ github.event_name }}"
)
ORG_CI_JOBS = {
    # P0 C.3: gitleaks, pip-audit, no-bytecode, sha-pins, actionlint and
    # Biome are one job; npm audit runs only in the nightly sink.
    "scanners",
    "codeql",
    "analyze",
}

_TOKEN = re.compile(
    r"\s*(?:(?P<string>'[^']*')|(?P<number>\d+)|(?P<op>&&|\|\||==|!=|>)"
    r"|(?P<punct>[(),!])|(?P<path>[A-Za-z_][A-Za-z0-9_.-]*))"
)


def evaluate_expression(expression: str, context: dict[str, object]) -> object:
    """Evaluate one `${{ ... }}` expression against a modelled context.

    A deliberately narrow model of GitHub's evaluator for the shapes the
    concurrency block uses: context paths, string and number literals, `==`,
    `!=`, `>`, `!`, `&&`, `||` (which return an operand, as GitHub's do),
    parentheses and `format()`. A missing context path is null; null
    compares as 0 in `>` and equals '' in `==`, as GitHub coerces both to 0. Anything else raises, so an expression this model
    cannot read never passes quietly. Ground truth stays a real run.
    """
    body = " ".join(expression.split())
    if not (body.startswith("${{") and body.endswith("}}")):
        raise AssertionError(f"not a single expression: {expression!r}")
    body = body[3:-2]
    tokens: list[tuple[str, str]] = []
    position = 0
    while position < len(body):
        match = _TOKEN.match(body, position)
        if match is None or match.end() == position:
            if body[position:].strip() == "":
                break
            raise AssertionError(f"unparsable at {body[position:]!r}")
        kind = match.lastgroup
        assert kind is not None
        tokens.append((kind, match.group(kind)))
        position = match.end()
    index = 0

    def peek() -> tuple[str, str] | None:
        return tokens[index] if index < len(tokens) else None

    def take(value: str | None = None) -> tuple[str, str]:
        nonlocal index
        token = peek()
        if token is None or (value is not None and token[1] != value):
            raise AssertionError(f"expected {value!r} at token {index}: {token}")
        index += 1
        return token

    def truthy(value: object) -> bool:
        return value not in (None, False, 0, "")

    def primary() -> object:
        kind, value = take()
        if kind == "string":
            return value[1:-1]
        if kind == "number":
            return int(value)
        if value == "(":
            result = disjunction()
            take(")")
            return result
        if kind == "path" and value == "format":
            take("(")
            arguments = [disjunction()]
            while peek() == ("punct", ","):
                take(",")
                arguments.append(disjunction())
            take(")")
            template = str(arguments[0])
            return re.sub(
                r"\{(\d+)\}", lambda m: str(arguments[int(m.group(1)) + 1]), template
            )
        if kind == "path":
            return context.get(value)
        raise AssertionError(f"unexpected token {value!r}")

    def unary() -> object:
        if peek() == ("punct", "!"):
            take("!")
            return not truthy(unary())
        return primary()

    def comparison() -> object:
        left = unary()
        token = peek()
        if token is not None and token[1] in ("==", "!=", ">"):
            operator = take()[1]
            right = unary()
            if operator == ">":
                return (0 if left is None else left) > (0 if right is None else right)
            # GitHub's loose equality: a missing property (null) equals ''.
            if {type(left), type(right)} == {type(None), str}:
                equal = "" in (left, right)
            else:
                equal = left == right
            return equal if operator == "==" else not equal
        return left

    def conjunction() -> object:
        left = comparison()
        while peek() == ("op", "&&"):
            take("&&")
            right = comparison()
            left = right if truthy(left) else left
        return left

    def disjunction() -> object:
        left = conjunction()
        while peek() == ("op", "||"):
            take("||")
            right = conjunction()
            left = left if truthy(left) else right
        return left

    result = disjunction()
    if index != len(tokens):
        raise AssertionError(f"trailing tokens: {tokens[index:]}")
    return result


def concurrency_for(
    event_name: str, pr_number: int | None, inputs_event: str | None = None
) -> tuple[str, bool]:
    """A direct (ruleset) run has no inputs context: `inputs.event` is null."""
    block = load_workflow()["concurrency"]
    context: dict[str, object] = {
        "github.event_name": event_name,
        "github.repository": REPO,
        "github.sha": SHA,
        "github.event.pull_request.number": pr_number,
        "inputs.event": inputs_event,
    }
    group = evaluate_expression(block["group"], context)
    cancel = evaluate_expression(block["cancel-in-progress"], context)
    assert isinstance(group, str), group
    assert isinstance(cancel, bool), cancel
    return group, cancel


class ConcurrencyTests(unittest.TestCase):
    """One group per pull request, cancel-in-progress; every other event keeps
    today's revision-keyed group and is never cancelled."""

    def legacy(self, event_name: str) -> str:
        return f"l9-core-{REPO}-{SHA}-{event_name}"

    def test_a_pull_request_is_grouped_by_its_number_and_cancels(self) -> None:
        self.assertEqual((PR_GROUP, True), concurrency_for("pull_request", 408))

    def test_every_activity_type_shares_the_pull_requests_group(self) -> None:
        """opened, synchronize, reopened and edited carry no action in the key,
        so an `edited` run joins the same group: it cancels an older in-flight
        run (or replaces a pending one) and re-evaluates the current head."""
        block = load_workflow()["concurrency"]
        for key in ("group", "cancel-in-progress"):
            with self.subTest(key=key):
                self.assertNotIn("github.event.action", block[key])
                self.assertNotIn("github.event.changes", block[key])
                self.assertNotIn("github.head_ref", block[key])

    def test_a_new_head_on_the_same_pull_request_shares_the_group(self) -> None:
        block = load_workflow()["concurrency"]
        context = {
            "github.event_name": "pull_request",
            "github.repository": REPO,
            "github.event.pull_request.number": 408,
        }
        groups = {
            evaluate_expression(block["group"], {**context, "github.sha": sha})
            for sha in (SHA, "f" * 40)
        }
        self.assertEqual({PR_GROUP}, groups)

    def test_different_pull_requests_never_share_a_group(self) -> None:
        self.assertNotEqual(
            concurrency_for("pull_request", 408)[0],
            concurrency_for("pull_request", 409)[0],
        )

    def test_merge_group_keeps_the_revision_group_and_is_never_cancelled(self) -> None:
        self.assertEqual(
            (self.legacy("merge_group"), False), concurrency_for("merge_group", None)
        )

    def test_other_events_keep_the_revision_group_and_are_never_cancelled(
        self,
    ) -> None:
        for event_name in ("workflow_dispatch", "push", "workflow_call"):
            with self.subTest(event_name=event_name):
                self.assertEqual(
                    (self.legacy(event_name), False),
                    concurrency_for(event_name, None),
                )

    def test_a_pr_number_on_another_event_does_not_select_the_pr_group(self) -> None:
        for event_name in ("merge_group", "workflow_dispatch", "push"):
            with self.subTest(event_name=event_name):
                self.assertEqual(
                    (self.legacy(event_name), False), concurrency_for(event_name, 408)
                )

    def test_an_unresolvable_pr_number_falls_back_to_the_revision_group(
        self,
    ) -> None:
        """Fail closed: no number means today's key and no cancellation."""
        self.assertEqual(
            (self.legacy("pull_request"), False), concurrency_for("pull_request", None)
        )

    def test_the_fallback_is_todays_key(self) -> None:
        """The fallback renders exactly the pre-lane interpolated group."""
        context = {
            "github.event_name": "merge_group",
            "github.repository": REPO,
            "github.sha": SHA,
        }
        legacy = re.sub(
            r"\$\{\{ ([a-z_.]+) \}\}",
            lambda m: str(evaluate_expression(f"${{{{ {m.group(1)} }}}}", context)),
            LEGACY_GROUP,
        )
        self.assertEqual(legacy, concurrency_for("merge_group", None)[0])

    def test_cancel_in_progress_is_true_only_for_the_pr_group(self) -> None:
        for event_name in ("pull_request", "merge_group", "workflow_dispatch", "push"):
            for number in (408, None):
                with self.subTest(event_name=event_name, number=number):
                    group, cancel = concurrency_for(event_name, number)
                    self.assertIs(group == PR_GROUP, cancel)

    def test_the_lane_changes_no_job_trigger_or_permission(self) -> None:
        document = load_workflow()
        self.assertEqual(ORG_CI_JOBS, set(document["jobs"]))
        self.assertEqual(
            {"pull_request", "merge_group", "workflow_dispatch", "workflow_call"},
            set(document["on"]),
        )
        self.assertEqual({"contents": "read"}, document["permissions"])

    def test_a_reusable_call_from_a_pull_request_never_joins_the_pr_group(
        self,
    ) -> None:
        """A workflow_call keeps the caller's event_name and payload, so a
        consumer's pull_request workflow calling org-ci would otherwise share
        the required run's group and could cancel it. The resolver identifies
        a reusable call by its required `inputs.event`; so does the key."""
        for inputs_event in ("pull_request", "push", "merge"):
            with self.subTest(inputs_event=inputs_event):
                self.assertEqual(
                    (self.legacy("pull_request"), False),
                    concurrency_for("pull_request", 408, inputs_event),
                )

    def test_the_key_uses_the_resolvers_reusable_call_signal(self) -> None:
        block = load_workflow()["concurrency"]
        for key in ("group", "cancel-in-progress"):
            with self.subTest(key=key):
                self.assertIn("inputs.event == ''", block[key])

    def test_the_model_rejects_an_expression_it_cannot_read(self) -> None:
        with self.assertRaises(AssertionError):
            evaluate_expression("${{ contains(github.ref, 'x') }}", {})
        with self.assertRaises(AssertionError):
            evaluate_expression("github.sha", {})


if __name__ == "__main__":
    unittest.main()

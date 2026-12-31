"""Remediation items (tools/remediation_items.py): keys, dedupe, classify, close.

Every GitHub call goes to an in-memory fake. No test here reaches the network:
in a hosted session a call to api.github.com acts on real repositories.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "remediation_items.py"
BOT = "l9-nightly-dispatch[bot]"
CORE = "Quantum-L9/l9-ci-core"
SUITE = ".github/workflows/nightly-full-suite.yml"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("remediation_items", TOOL)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


items = _load()


class FakeGitHub:
    """Issues, labels and comments of any number of repositories."""

    def __init__(self) -> None:
        self.issues: dict[str, list[dict[str, Any]]] = {}
        self.comments: list[tuple[str, int, str]] = []
        self.labels: dict[str, list[str]] = {}
        self.writes: list[tuple[str, str]] = []
        self.refuse_create_after: int | None = None

    def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        parts = path.split("?")[0].strip("/").split("/")
        repository = f"{parts[1]}/{parts[2]}"
        rest = parts[3:]
        held = self.issues.setdefault(repository, [])
        if method != "GET":
            self.writes.append((method, path))
        if method == "GET" and rest == ["issues"]:
            page = int(path.split("page=")[-1])
            return 200, held[(page - 1) * 100 : page * 100]
        if method == "GET" and rest == ["labels"]:
            return 200, [{"name": n} for n in self.labels.get(repository, [])]
        if method == "POST" and rest == ["issues"]:
            created = sum(1 for m, p in self.writes if m == "POST" and p == path) - 1
            if (
                self.refuse_create_after is not None
                and created >= self.refuse_create_after
            ):
                return 403, {"message": "You have exceeded a secondary rate limit"}
            issue = {
                "number": len(held) + 1,
                "state": "open",
                "user": {"login": BOT},
                **body,
            }
            held.append(issue)
            return 201, issue
        if method == "PATCH" and rest[0] == "issues":
            issue = held[int(rest[1]) - 1]
            issue.update(body)
            return 200, issue
        if method == "POST" and rest[-1] == "comments":
            self.comments.append((repository, int(rest[1]), body["body"]))
            return 201, {}
        raise AssertionError(f"unexpected call {method} {path}")


def run(
    conclusion: str = "failure", path: str = SUITE, **changes: Any
) -> dict[str, Any]:
    return {
        "id": 7,
        "name": "Nightly full suite (Core)",
        "path": path,
        "status": "completed",
        "conclusion": conclusion,
        "event": "schedule",
        "head_branch": "main",
        "head_sha": "a" * 40,
        "html_url": "https://github.com/Quantum-L9/l9-ci-core/actions/runs/7",
        "repository": {"full_name": CORE},
        "head_repository": {"full_name": CORE},
        **changes,
    }


def job(name: str, conclusion: str, *failed: str) -> dict[str, Any]:
    return {
        "name": name,
        "conclusion": conclusion,
        "html_url": f"https://github.com/Quantum-L9/l9-ci-core/actions/runs/7/job/{abs(hash(name)) % 1000}",
        "steps": [{"name": step, "conclusion": "failure"} for step in failed],
    }


def receipt(directory: Path, repository: str, result: str, **verdict: Any) -> None:
    """A receipt directory as the full suite uploads it; enforce is stubbed."""
    slug = repository.lower().replace("/", "-")
    out = directory / f"l9-core-analyze-receipt-7-1-nightly-full-suite-{slug}"
    out.mkdir(parents=True)
    (out / "l9-core-analyze-receipt.json").write_text(
        json.dumps(
            {
                "tested_revision": "b" * 40,
                "core_sha": "c" * 40,
                "run_id": 7,
                "verdict": {"result": result, "failure_kind": "none", **verdict},
            }
        ),
        encoding="utf-8",
    )


class Enforced(unittest.TestCase):
    """Replace analyze_receipt.enforce with the verdict a test names."""

    def setUp(self) -> None:
        self.verdicts: dict[str, tuple[bool, list[str]]] = {}
        original = items.analyze_receipt.enforce

        def enforce(directory: Path) -> tuple[bool, list[str]]:
            for slug, verdict in self.verdicts.items():
                if directory.name.endswith(slug):
                    return verdict
            raise AssertionError(f"no verdict named for {directory.name}")

        items.analyze_receipt.enforce = enforce
        self.addCleanup(setattr, items.analyze_receipt, "enforce", original)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.receipts = Path(temp.name)


class KeyTests(unittest.TestCase):
    def test_a_key_is_stable_and_separates_kinds_and_fields(self) -> None:
        one = items.item_key("run", "a/b", "w.yml", "job")
        self.assertEqual(one, items.item_key("run", "a/b", "w.yml", "job"))
        self.assertNotEqual(one, items.item_key("run", "a/b", "w.yml", "job2"))
        self.assertNotEqual(one, items.item_key("security", "a/b", "w.yml", "job"))
        self.assertRegex(one, r"^[0-9a-f]{64}$")

    def test_an_unknown_kind_is_refused(self) -> None:
        with self.assertRaises(items.ItemError):
            items.item_key("other", "x")

    def test_the_marker_is_not_the_rolling_trackers(self) -> None:
        # The issue remediation skill treats the tracker's marker and title as
        # a standing issue it must not automate; an item must carry neither.
        text = items.marker("run", "0" * 64)
        self.assertNotIn("l9-nightly-findings", text)
        self.assertIsNotNone(items.MARKER.search(text))


class ReconcileTests(unittest.TestCase):
    def plan(self, *names: str) -> Any:
        return items.Plan(
            desired=[
                items.Item(
                    "run", items.item_key("run", name), f"T {name}", f"B {name}", "E"
                )
                for name in names
            ]
        )

    def test_first_evidence_opens_one_issue_and_a_repeat_changes_nothing(self) -> None:
        github = FakeGitHub()
        first = items.reconcile(github, CORE, BOT, self.plan("a"))
        self.assertEqual([1], first["opened"])
        writes = len(github.writes)
        second = items.reconcile(github, CORE, BOT, self.plan("a"))
        self.assertEqual([1], second["unchanged"])
        self.assertEqual(writes, len(github.writes))
        self.assertEqual([], github.comments)
        self.assertEqual(1, len(github.issues[CORE]))

    def test_changed_evidence_rewrites_the_body_without_a_comment(self) -> None:
        github = FakeGitHub()
        items.reconcile(github, CORE, BOT, self.plan("a"))
        plan = self.plan("a")
        plan.desired[0] = items.Item("run", plan.desired[0].key, "T a", "new", "E")
        result = items.reconcile(github, CORE, BOT, plan)
        self.assertEqual([1], result["updated"])
        self.assertEqual([], github.comments)
        self.assertIn("new", github.issues[CORE][0]["body"])

    def test_resolution_closes_with_evidence_and_only_what_is_open(self) -> None:
        github = FakeGitHub()
        plan = self.plan("a")
        items.reconcile(github, CORE, BOT, plan)
        key = ("run", plan.desired[0].key)
        green = items.Plan(resolved={key: "the job succeeded in run 9"})
        self.assertEqual([1], items.reconcile(github, CORE, BOT, green)["closed"])
        issue = github.issues[CORE][0]
        self.assertEqual(
            ("closed", "completed"), (issue["state"], issue["state_reason"])
        )
        self.assertIn("run 9", github.comments[0][2])
        # A second green run finds nothing open: no comment, no write.
        writes = len(github.writes)
        self.assertEqual([], items.reconcile(github, CORE, BOT, green)["closed"])
        self.assertEqual(writes, len(github.writes))

    def test_a_recurrence_reopens_the_same_issue(self) -> None:
        github = FakeGitHub()
        plan = self.plan("a")
        items.reconcile(github, CORE, BOT, plan)
        key = ("run", plan.desired[0].key)
        items.reconcile(github, CORE, BOT, items.Plan(resolved={key: "green"}))
        again = items.reconcile(github, CORE, BOT, self.plan("a"))
        self.assertEqual([1], again["reopened"])
        self.assertEqual(1, len(github.issues[CORE]))
        self.assertEqual("open", github.issues[CORE][0]["state"])
        self.assertIn("recurred", github.comments[-1][2])

    def test_a_failure_and_a_resolution_of_one_key_keep_it_open(self) -> None:
        github = FakeGitHub()
        plan = self.plan("a")
        plan.resolved[("run", plan.desired[0].key)] = "green"
        self.assertEqual([1], items.reconcile(github, CORE, BOT, plan)["opened"])

    def test_authoritative_kind_closes_what_is_no_longer_desired(self) -> None:
        github = FakeGitHub()
        both = items.Plan(
            desired=[
                items.Item("security", items.item_key("security", n), n, n)
                for n in "ab"
            ]
        )
        items.reconcile(github, CORE, BOT, both)
        run_item = self.plan("job")
        items.reconcile(github, CORE, BOT, run_item)
        only_a = items.Plan(desired=[both.desired[0]])
        result = items.reconcile(
            github,
            CORE,
            BOT,
            only_a,
            authoritative=("security",),
            close_evidence="scan 3",
        )
        self.assertEqual(1, len(result["closed"]))
        states = {issue["title"]: issue["state"] for issue in github.issues[CORE]}
        self.assertEqual({"a": "open", "b": "closed", "T job": "open"}, states)

    def test_only_the_creators_marked_issues_are_items(self) -> None:
        github = FakeGitHub()
        key = items.item_key("run", "a")
        github.issues[CORE] = [
            {"number": 1, "state": "open", "body": "<!-- l9-nightly-findings -->"},
            {
                "number": 2,
                "state": "open",
                "body": items.marker("run", key),
                "pull_request": {},
            },
        ]
        self.assertEqual({}, items.existing_items(github, CORE, BOT))

    def test_new_issues_are_bounded_and_ordered_by_weight(self) -> None:
        github = FakeGitHub()
        plan = items.Plan(
            desired=[
                items.Item(
                    "security",
                    items.item_key("security", str(n)),
                    f"w{n}",
                    "b",
                    weight=n,
                )
                for n in range(5)
            ]
        )
        result = items.reconcile(github, CORE, BOT, plan, max_new=2)
        self.assertEqual(3, result["deferred"])
        self.assertEqual(["w4", "w3"], [i["title"] for i in github.issues[CORE]])

    def test_a_rate_limit_after_a_write_defers_and_a_first_refusal_fails(self) -> None:
        github = FakeGitHub()
        github.refuse_create_after = 1
        result = items.reconcile(github, CORE, BOT, self.plan("a", "b", "c"))
        self.assertTrue(result["rate_limited"])
        self.assertEqual((1, 2), (len(result["opened"]), result["deferred"]))
        refused = FakeGitHub()
        refused.refuse_create_after = 0
        with self.assertRaisesRegex(items.ItemError, "secondary rate limit"):
            items.reconcile(refused, CORE, BOT, self.plan("a"))

    def test_only_labels_the_repository_already_has_are_applied(self) -> None:
        github = FakeGitHub()
        github.labels[CORE] = ["bug", "question"]
        items.reconcile(github, CORE, BOT, self.plan("a"))
        self.assertEqual(["bug"], github.issues[CORE][0]["labels"])


class EligibilityTests(unittest.TestCase):
    def test_only_a_trusted_default_branch_run_of_the_repository_is_read(self) -> None:
        self.assertEqual((True, ""), items.eligible(run(), "main"))
        for change in (
            {"event": "pull_request"},
            {"event": "push"},
            {"head_branch": "feature"},
            {"head_repository": {"full_name": "fork/l9-ci-core"}},
            {"status": "in_progress"},
        ):
            with self.subTest(change=change):
                self.assertFalse(items.eligible(run(**change), "main")[0])


class RunPlanTests(Enforced):
    def plans(self, jobs: list[dict[str, Any]], **options: Any) -> dict[str, Any]:
        options.setdefault("route_legs", True)
        options.setdefault("receipts", self.receipts)
        return items.run_plans(options.pop("run", run()), jobs, **options)

    def test_a_failed_leg_opens_in_the_repository_it_ran_for(self) -> None:
        receipt(self.receipts, "Quantum-L9/SEO-Bot", "incomplete")
        self.verdicts["quantum-l9-seo-bot"] = (
            False,
            ["receipt incomplete: counts unknown"],
        )
        plans = self.plans(
            [
                job(
                    "Full suite Quantum-L9/SEO-Bot",
                    "failure",
                    "Enforce the Analyze receipt",
                )
            ]
        )
        (item,) = plans["Quantum-L9/SEO-Bot"].desired
        self.assertIn("`receipt-incomplete`", item.body)
        self.assertIn("counts unknown", item.body)
        self.assertEqual([], plans[CORE].desired)

    def test_a_failed_leg_with_no_receipt_is_missing_evidence(self) -> None:
        plans = self.plans([job("Full suite Quantum-L9/SEO-Bot", "failure", "Verify")])
        self.assertIn("`missing-evidence`", plans["Quantum-L9/SEO-Bot"].desired[0].body)

    def test_the_receipts_failure_kind_and_failed_tests_are_reported(self) -> None:
        receipt(self.receipts, "Quantum-L9/SEO-Bot", "fail", failure_kind="command")
        directory = next(self.receipts.iterdir())
        (directory / "pytest-sessions-test.jsonl").write_text(
            json.dumps({"outcomes": {"failed": ["t::b", "t::a"], "errored": ["t::c"]}})
            + "\n",
            encoding="utf-8",
        )
        (directory / items.FAILURE_SIDECAR).write_text(
            json.dumps({"phase": "test", "command": "make test", "exit": 2}),
            encoding="utf-8",
        )
        self.verdicts["quantum-l9-seo-bot"] = (False, ["receipt fail"])
        body = (
            self.plans([job("Full suite Quantum-L9/SEO-Bot", "failure", "Verify")])[
                "Quantum-L9/SEO-Bot"
            ]
            .desired[0]
            .body
        )
        self.assertIn("`command`", body)
        self.assertLess(body.index("t::a"), body.index("t::b"))
        self.assertIn("`make test` exited `2`", body)

    def test_a_green_leg_closes_only_on_an_accepted_receipt_that_ran_a_suite(
        self,
    ) -> None:
        name = "Full suite Quantum-L9/SEO-Bot"
        key = ("run", items.item_key("run", CORE.lower(), SUITE, name))
        # No receipt: green proves nothing.
        self.assertNotIn(
            key, self.plans([job(name, "success")])["Quantum-L9/SEO-Bot"].resolved
        )
        receipt(self.receipts, "Quantum-L9/SEO-Bot", "pass")
        self.verdicts["quantum-l9-seo-bot"] = (True, ["receipt pass"])
        resolved = self.plans([job(name, "success")])["Quantum-L9/SEO-Bot"].resolved
        self.assertIn("b" * 40, resolved[key])
        self.assertIn("c" * 40, resolved[key])

    def test_a_leg_that_ran_no_suite_never_closes(self) -> None:
        receipt(
            self.receipts,
            "Quantum-L9/SEO-Bot",
            "incomplete",
            repository_verification="not_applicable",
        )
        self.verdicts["quantum-l9-seo-bot"] = (True, ["no suite is claimed"])
        plans = self.plans([job("Full suite Quantum-L9/SEO-Bot", "success")])
        self.assertEqual({}, plans["Quantum-L9/SEO-Bot"].resolved)

    def test_cancelled_and_timed_out_jobs_are_failures(self) -> None:
        plans = self.plans(
            [job("Plan the nightly full suite", "cancelled"), job("Other", "timed_out")]
        )
        bodies = [item.body for item in plans[CORE].desired]
        self.assertEqual(2, len(bodies))
        self.assertTrue(any("`cancelled`" in b for b in bodies))
        self.assertTrue(any("`timed-out`" in b for b in bodies))

    def test_skipped_and_advisory_jobs_are_not_items(self) -> None:
        plans = self.plans(
            [
                job("Unresolved repositories", "skipped"),
                job("Shadow evaluation (advisory)", "failure", "Evaluate"),
            ],
            run=run("success"),
        )
        self.assertEqual([], plans[CORE].desired)

    def test_a_run_that_failed_before_any_job_is_one_item(self) -> None:
        plans = self.plans([], run=run("startup_failure"))
        (item,) = plans[CORE].desired
        self.assertIn(items.WHOLE_RUN, item.title)
        self.assertIn("`infrastructure`", item.body)
        green = self.plans([], run=run("success"))
        self.assertIn(("run", item.key), green[CORE].resolved)

    def test_without_routing_every_item_stays_in_the_workflows_repository(self) -> None:
        plans = self.plans(
            [job("Nightly Quantum-L9/SEO-Bot", "failure", "Report")],
            route_legs=False,
            receipts=None,
        )
        self.assertEqual([CORE], list(plans))
        self.assertIn("`step-failure`", plans[CORE].desired[0].body)

    def test_a_leg_of_another_owner_is_not_routed(self) -> None:
        plans = self.plans(
            [job("Nightly other-org/thing", "failure", "x")], receipts=None
        )
        self.assertEqual([CORE], list(plans))

    def test_a_job_keeps_one_key_whatever_step_fails(self) -> None:
        first = self.plans([job("Deploy", "failure", "Log in")], receipts=None)
        second = self.plans([job("Deploy", "failure", "Render secrets")], receipts=None)
        self.assertEqual(first[CORE].desired[0].key, second[CORE].desired[0].key)


class OwnNightTests(Enforced):
    """A repository's own night (AGENTS.md section 113): one run holds both nightlies,
    under its callers' names, and is still going when its items are published."""

    HOME = "Quantum-L9/SEO-Bot"
    LEG = "Full suite Quantum-L9/SEO-Bot"
    SCAN = "Nightly Quantum-L9/SEO-Bot"

    def own_run(self, **changes: Any) -> dict[str, Any]:
        home = {"full_name": self.HOME}
        return run(
            path=".github/workflows/l9-nightly.yml",
            status="in_progress",
            conclusion=None,
            repository=home,
            head_repository=home,
            **changes,
        )

    def plan(self, *jobs: dict[str, Any]) -> Any:
        plans = items.run_plans(
            self.own_run(), list(jobs), route_legs=True, receipts=self.receipts
        )
        self.assertEqual([self.HOME], list(plans))
        return plans[self.HOME]

    def test_a_legs_key_is_the_one_cores_run_gave_it(self) -> None:
        for name, path in (
            (self.LEG, SUITE),
            (self.SCAN, ".github/workflows/nightly-sink.yml"),
        ):
            with self.subTest(name):
                (old,) = items.run_plans(
                    run(path=path), [job(name, "failure", "x")], route_legs=True
                )[self.HOME].desired
                nested = f"night / {'sink' if name == self.SCAN else 'suite'} / {name}"
                (new,) = self.plan(job(nested, "failure", "x")).desired
                self.assertEqual(old.key, new.key)
        # Any other job of the caller's is an item of the caller's own.
        (plan_job,) = self.plan(job("night / sink / Plan", "failure")).desired
        self.assertEqual(
            items.item_key(
                "run",
                self.HOME.lower(),
                ".github/workflows/l9-nightly.yml",
                "night / sink / Plan",
            ),
            plan_job.key,
        )

    def test_only_the_suites_leg_is_judged_by_its_receipt(self) -> None:
        receipt(self.receipts, self.HOME, "fail")
        self.verdicts["seo-bot"] = (False, ["receipt fail"])
        plan = self.plan(
            job(f"night / suite / {self.LEG}", "failure", "Verify"),
            job(f"night / sink / {self.SCAN}", "success"),
        )
        self.assertEqual([f"night / suite / {self.LEG}"], [self.name(plan)])
        self.assertEqual(1, len(plan.resolved), "the scan's leg closes on its own")

    def name(self, plan: Any) -> str:
        (item,) = plan.desired
        return str(item.title.split(" / ", 1)[1])

    def test_the_apps_open_item_is_updated_then_closed(self) -> None:
        github = FakeGitHub()
        old = items.run_plans(run(), [job(self.LEG, "failure")], route_legs=True)
        items.reconcile(github, self.HOME, BOT, old[self.HOME])
        receipt(self.receipts, self.HOME, "pass")
        self.verdicts["seo-bot"] = (True, ["receipt pass"])
        asked: list[str] = []

        def by_creator(method: str, path: str, body: Any) -> tuple[int, Any]:
            if method == "GET" and "/issues?" in path:
                asked.append(path.split("creator=")[1].split("&")[0])
                if "github-actions" in asked[-1]:
                    return 200, []
            return github(method, path, body)

        result = items.reconcile(
            by_creator,
            self.HOME,
            "github-actions[bot]",
            self.plan(job(f"night / suite / {self.LEG}", "success")),
            inherited=BOT,
        )
        self.assertEqual(([1], []), (result["closed"], result["opened"]))
        self.assertEqual(2, len(asked))

    def test_only_the_run_the_tool_is_in_may_still_be_going(self) -> None:
        document = self.own_run()
        self.assertEqual((True, ""), items.eligible(document, "main", "7"))
        for current in ("", "8"):
            self.assertFalse(items.eligible(document, "main", current)[0])


class HarvestLegTests(unittest.TestCase):
    """A harvest leg opens no item in a repository's own night (AGENTS.md section 103).

    The night's one run holds the harvest too, so each failed leg became an item. A
    leg's name carries the harvested run's id, so no later job ever closed one.
    """

    HOME = "Quantum-L9/SEO-Bot"
    PATH = ".github/workflows/l9-nightly.yml"
    CREATOR = "github-actions[bot]"
    LEG = "night / harvest / Harvest quantum-l9-seo-bot 52676438571"
    CALLED = f"{LEG} / Publish failure feedback"
    HARVEST = f"{CORE}/.github/workflows/pr-failure-harvest.yml@{'d' * 40}"
    #: Failed jobs that only resemble a leg. Each one is still an item.
    LOOK_ALIKES = (
        "night / harvest / Plan the harvest",
        "night / harvest / Record the harvest",
        "night / harvest / Harvest quantum-l9-other 52676438571 / Publish",
        "night / harvest / Harvest quantum-l9-seo-bot-two 52676438571 / Publish",
        "night / harvest / Harvest quantum-l9-seo-bot 052676438571 / Publish",
        "night / harvest / Harvest quantum-l9-seo-bot latest / Publish",
        "night / harvest / Harvest quantum-l9-seo-bot / Publish",
        "night / harvest / Re-Harvest quantum-l9-seo-bot 52676438571 / Publish",
        "night / harvest / Harvest quantum-l9-seo-bot 52676438571 / Publish / More",
        "night / harvesting / Harvest quantum-l9-seo-bot 52676438571 / Publish",
        "night / suite / Harvest quantum-l9-seo-bot 52676438571 / Publish",
        "harvest / Harvest quantum-l9-seo-bot 52676438571 / Publish",
        "Harvest quantum-l9-seo-bot 52676438571 / Publish",
        "Harvest quantum-l9-seo-bot 52676438571",
    )

    def setUp(self) -> None:
        self.github = FakeGitHub()

    def night(self, *, harvest: bool = True, **changes: Any) -> dict[str, Any]:
        home = {"full_name": self.HOME}
        called = [{"path": self.HARVEST}] if harvest else []
        return run(
            **{
                "path": self.PATH,
                "name": "L9 nightly",
                "status": "in_progress",
                "conclusion": None,
                "repository": home,
                "head_repository": home,
                "referenced_workflows": called,
                **changes,
            }
        )

    def plan(self, document: dict[str, Any], *jobs: dict[str, Any]) -> Any:
        return items.run_plans(document, list(jobs), route_legs=True)[self.HOME]

    def publish(self, document: dict[str, Any], *jobs: dict[str, Any]) -> Any:
        return items.reconcile(
            self.github, self.HOME, self.CREATOR, self.plan(document, *jobs)
        )

    def held(self, name: str, creator: str = CREATOR, **changes: Any) -> dict[str, Any]:
        """An open issue as the tool wrote it before it knew the leg."""
        (item,) = self.plan(self.night(harvest=False), job(name, "failure")).desired
        issues = self.github.issues.setdefault(self.HOME, [])
        issue = {
            "number": len(issues) + 1,
            "state": "open",
            "user": {"login": creator},
            "title": item.title,
            "body": items.full_body(item),
            **changes,
        }
        issues.append(issue)
        return issue

    def test_a_failed_leg_is_no_item(self) -> None:
        for name in (self.CALLED, self.LEG, f"a / b / {self.CALLED}"):
            for conclusion in ("failure", "cancelled", "timed_out"):
                with self.subTest(name=name, conclusion=conclusion):
                    plan = self.plan(self.night(), job(name, conclusion, "Build"))
                    self.assertEqual([], plan.desired)

    def test_a_job_that_resembles_a_leg_is_still_an_item(self) -> None:
        for name in self.LOOK_ALIKES:
            with self.subTest(name):
                (item,) = self.plan(self.night(), job(name, "failure", "x")).desired
                self.assertIn(name, item.title)

    def test_only_a_run_that_calls_cores_harvest_has_legs(self) -> None:
        for called in (
            [],
            [{"path": f"{CORE}/.github/workflows/nightly-sink.yml@{'d' * 40}"}],
            [{"path": self.HARVEST.replace(CORE, "Quantum-L9/other")}],
            [{"path": f"x{self.HARVEST}"}],
        ):
            with self.subTest(called):
                document = self.night(referenced_workflows=called)
                plan = self.plan(document, job(self.CALLED, "failure", "x"))
                self.assertEqual(1, len(plan.desired))

    def test_the_other_items_of_the_night_are_unchanged(self) -> None:
        jobs = [
            job("night / sink / Nightly Quantum-L9/SEO-Bot", "failure", "Scan"),
            job("night / suite / Full suite Quantum-L9/SEO-Bot", "failure", "Verify"),
            job("night / suite / Plan the nightly full suite", "success"),
        ]
        with_leg = self.plan(self.night(), *jobs, job(self.CALLED, "failure", "x"))
        without = self.plan(self.night(harvest=False), *jobs)
        self.assertEqual(without.desired, with_leg.desired)
        self.assertEqual(without.resolved, with_leg.resolved)
        self.assertEqual(2, len(with_leg.desired))

    def test_a_finished_night_that_only_a_leg_failed_is_no_whole_run_item(self) -> None:
        # Read again after it ended (a replay): the leg says why the run is red.
        document = self.night(status="completed", conclusion="failure")
        plan = self.plan(document, job(self.CALLED, "failure", "x"))
        self.assertEqual([], plan.desired)

    def test_an_item_opened_for_a_leg_is_closed_with_the_reason(self) -> None:
        issue = self.held(self.CALLED)
        result = self.publish(self.night(), job(self.CALLED, "failure", "x"))
        self.assertEqual([1], result["closed"])
        self.assertEqual("closed", issue["state"])
        self.assertEqual("not_planned", issue["state_reason"])
        ((_, number, comment),) = self.github.comments
        self.assertEqual(1, number)
        self.assertIn("harvest leg", comment)
        self.assertIn("nightly record", comment)
        # Once: the next night finds it closed and says nothing more.
        again = self.publish(self.night(), job("night / sink / Plan", "success"))
        self.assertEqual([], again["closed"])
        self.assertEqual(1, len(self.github.comments))

    def test_it_closes_on_a_night_without_that_leg(self) -> None:
        self.held(self.CALLED)
        result = self.publish(self.night(), job("night / sink / Plan", "success"))
        self.assertEqual([1], result["closed"])

    def test_nothing_else_is_closed(self) -> None:
        for name in self.LOOK_ALIKES:
            self.held(name)
        leg = self.held(self.CALLED)
        key = items.MARKER.search(leg["body"]).group(0)
        other = items.marker("run", "0" * 64)
        self.github.issues[self.HOME].pop()
        # Another creator's, one with another job's key, one that lost its marker,
        # one whose text no longer names the leg, and a security item.
        self.held(self.CALLED, creator="someone")
        self.held(self.CALLED, creator=BOT)
        self.held(self.CALLED, body=leg["body"].replace(key, other))
        self.held(self.CALLED, body=leg["body"].replace(key, ""))
        self.held(self.CALLED, body=f"edited\n\n{key}\n")
        self.held(self.CALLED, body=leg["body"].replace("kind=run", "kind=security"))
        before = json.dumps(self.github.issues)
        result = self.publish(self.night(), job(self.CALLED, "failure", "x"))
        self.assertEqual([], result["closed"])
        self.assertEqual(before, json.dumps(self.github.issues))
        self.assertEqual([], self.github.comments)

    def test_text_after_the_run_id_is_not_a_leg(self) -> None:
        for name in (f"{self.LEG} again / Publish failure feedback", f"{self.LEG}x"):
            with self.subTest(name):
                (item,) = self.plan(self.night(), job(name, "failure", "x")).desired
                self.assertIn(name, item.title)

    def test_an_issue_of_the_inherited_creator_stays_open(self) -> None:
        # Core's App opened no harvest item, so one that carries its name is not ours.
        issue = self.held(self.CALLED, creator=BOT)
        result = items.reconcile(
            self.github,
            self.HOME,
            self.CREATOR,
            self.plan(self.night(), job(self.CALLED, "failure", "x")),
            inherited=BOT,
        )
        self.assertEqual([], result["closed"])
        self.assertEqual("open", issue["state"])
        self.assertEqual([], self.github.comments)

    def test_a_run_without_cores_harvest_closes_none(self) -> None:
        self.held(self.CALLED)
        document = self.night(harvest=False)
        result = self.publish(document, job("night / sink / Plan", "success"))
        self.assertEqual([], result["closed"])

    def test_the_leg_names_are_the_workflows_own(self) -> None:
        # The identity is spelled in two workflows and one tool: hold them together.
        workflows = ROOT / ".github" / "workflows"
        night = yaml.safe_load((workflows / "self-nightly.yml").read_text("utf-8"))
        harvest = yaml.safe_load(
            (workflows / "pr-failure-harvest.yml").read_text("utf-8")
        )
        (caller,) = [
            key
            for key, body in night["jobs"].items()
            if str(body.get("uses", "")).endswith("/pr-failure-harvest.yml")
        ]
        leg = harvest["jobs"]["harvest"]["name"]
        for expression, value in (
            ("${{ matrix.slug }}", "quantum-l9-seo-bot"),
            ("${{ matrix.run_id }}", "52676438571"),
        ):
            self.assertIn(expression, leg)
            leg = leg.replace(expression, value)
        self.assertEqual(self.LEG, f"night / {caller} / {leg}")

    def test_the_command_reports_the_failed_legs(self) -> None:
        jobs = [
            job(self.CALLED, "failure", "Build feedback event"),
            job(self.CALLED.replace("571", "606"), "success"),
            job("night / sink / Nightly Quantum-L9/SEO-Bot", "success"),
        ]
        document = self.night(run_attempt=2)
        self.held(self.CALLED)

        def transport(token: str, prefix: str) -> Any:
            def call(method: str, path: str, body: Any) -> tuple[int, Any]:
                if path == f"/repos/{self.HOME}/actions/runs/7":
                    return 200, document
                if path == f"/repos/{self.HOME}":
                    return 200, {"default_branch": "main"}
                if path.startswith(f"/repos/{self.HOME}/actions/runs/7/jobs"):
                    return 200, {"jobs": jobs}
                return self.github(method, path, body)

            return call

        with tempfile.TemporaryDirectory() as temp:
            page = Path(temp) / "summary.md"
            out = io.StringIO()
            with (
                unittest.mock.patch.object(
                    items.nightly_apply, "http_transport", transport
                ),
                unittest.mock.patch.dict(
                    os.environ,
                    {
                        items.TOKEN_ENV: "write",
                        "GITHUB_RUN_ID": "7",
                        "GITHUB_STEP_SUMMARY": str(page),
                    },
                ),
                contextlib.redirect_stdout(out),
            ):
                code = items.main(
                    ["run", "--repository", self.HOME, "--run-id", "7", "--current"]
                    + ["--creator", self.CREATOR, "--route-legs"]
                )
            self.assertEqual(0, code)
            self.assertTrue(page.is_file(), "the run's summary names the legs")
            text = page.read_text(encoding="utf-8")
        self.assertIn("1 of 2 harvest legs failed", text)
        self.assertIn("pr-failure-harvest-record-7-2", text)
        self.assertIn("1 of 2 harvest legs failed", out.getvalue())
        self.assertIn('"closed": [1]', out.getvalue())
        self.assertIn('"opened": []', out.getvalue())


class SecurityPlanTests(unittest.TestCase):
    def plan(
        self, alerts: dict[int, dict[str, str]], excluded: set[int] = set(), **kw: Any
    ) -> Any:
        return items.security_plan(
            "Quantum-L9/SEO-Bot",
            alerts,
            excluded,
            kw.get("vulns", {}),
            kw.get("waived", ()),
            lambda category: "gitleaks" if category == "gitleaks" else "Semgrep",
            lambda category: category.removeprefix("l9-central/").rstrip("/"),
            "https://example.invalid/run",
        )

    def alert(
        self, rule: str, category: str = "l9-central/gitleaks", **more: str
    ) -> dict[str, str]:
        return {
            "rule": rule,
            "category": category,
            "path": "a.ts",
            "url": "u",
            "severity": "",
            **more,
        }

    def test_one_item_per_scanner_and_rule(self) -> None:
        plan = self.plan(
            {
                1: self.alert("r1"),
                2: self.alert("r1"),
                3: self.alert("r2"),
                4: self.alert("r1", "l9-central/python/"),
            }
        )
        self.assertEqual(3, len(plan.desired))
        self.assertEqual(3, len({item.key for item in plan.desired}))
        self.assertTrue(
            any("2 open counted finding(s)" in item.body for item in plan.desired)
        )

    def test_excluded_alerts_make_no_item(self) -> None:
        plan = self.plan({1: self.alert("r1"), 2: self.alert("r2")}, {1})
        self.assertEqual(
            ["Security finding: r2 (gitleaks)"], [i.title for i in plan.desired]
        )
        self.assertEqual([], self.plan({1: self.alert("r1")}, {1}).desired)

    def test_category_spelling_does_not_change_the_key(self) -> None:
        one = self.plan({1: self.alert("r", "l9-central/python/")}).desired[0].key
        two = self.plan({9: self.alert("r", "l9-central/python")}).desired[0].key
        self.assertEqual(one, two)

    def test_a_vulnerability_is_an_item_unless_waived(self) -> None:
        vulns = {
            "pkg==1.0 CVE-1": {
                "name": "pkg",
                "version": "1.0",
                "id": "CVE-1",
                "fix_versions": ["1.1"],
            }
        }
        (item,) = self.plan({}, vulns=vulns).desired
        self.assertIn("pkg", item.title)
        self.assertIn("1.1", item.body)
        self.assertEqual(
            [], self.plan({}, vulns=vulns, waived=["pkg==1.0 CVE-1"]).desired
        )

    def test_severity_orders_what_opens_first(self) -> None:
        plan = self.plan(
            {1: self.alert("low"), 2: self.alert("crit", severity="critical")}
        )
        weights = {item.title: item.weight for item in plan.desired}
        self.assertGreater(
            weights["Security finding: crit (gitleaks)"],
            weights["Security finding: low (gitleaks)"],
        )


class CommandTests(Enforced):
    """The `run` command end to end, over one fake that also serves the run."""

    def setUp(self) -> None:
        super().setUp()
        self.github = FakeGitHub()
        self.run_document = run()
        self.jobs = [job("Full suite Quantum-L9/SEO-Bot", "failure", "Verify")]
        self.default_branch = "main"
        self.prefixes: list[str] = []

        def transport(token: str, prefix: str) -> Any:
            self.prefixes.append(prefix)

            def call(method: str, path: str, body: Any) -> tuple[int, Any]:
                if path == f"/repos/{CORE}/actions/runs/7":
                    return 200, self.run_document
                if path == f"/repos/{CORE}":
                    return 200, {"default_branch": self.default_branch}
                if path.startswith(f"/repos/{CORE}/actions/runs/7/jobs"):
                    page = int(path.split("page=")[-1])
                    return 200, {"jobs": self.jobs[(page - 1) * 100 : page * 100]}
                return self.github(method, path, body)

            return call

        original = items.nightly_apply.http_transport
        items.nightly_apply.http_transport = transport
        self.addCleanup(setattr, items.nightly_apply, "http_transport", original)
        self.environment = unittest.mock.patch.dict(
            os.environ, {items.TOKEN_ENV: "write", items.READ_TOKEN_ENV: "read"}
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def invoke(self, *extra: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = items.main(
                ["run", "--repository", CORE, "--run-id", "7", "--creator", BOT, *extra]
            )
        return code, out.getvalue()

    def test_a_failed_leg_is_published_in_its_repository_once(self) -> None:
        code, out = self.invoke("--route-legs", "--receipts", str(self.receipts))
        self.assertEqual(0, code)
        (issue,) = self.github.issues["Quantum-L9/SEO-Bot"]
        self.assertIn("`missing-evidence`", issue["body"])
        self.assertIn('"opened": [1]', out)
        # The writer is bound to the owner, the reader to the run's repository.
        self.assertEqual(["/repos/Quantum-L9/", f"/repos/{CORE}"], self.prefixes)
        _, again = self.invoke("--route-legs", "--receipts", str(self.receipts))
        self.assertIn('"unchanged": [1]', again)
        self.assertEqual(1, len(self.github.issues["Quantum-L9/SEO-Bot"]))

    def test_receipts_judge_only_the_workflow_that_writes_them(self) -> None:
        self.run_document = run(path=".github/workflows/nightly-sink.yml")
        self.invoke("--route-legs", "--receipts", str(self.receipts))
        (issue,) = self.github.issues["Quantum-L9/SEO-Bot"]
        self.assertIn("`step-failure`", issue["body"])

    def test_the_run_the_tool_is_in_is_read_only_when_it_says_so(self) -> None:
        # The last job of a repository's own night (AGENTS.md section 113).
        self.run_document = run(status="in_progress", conclusion=None)
        with unittest.mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "7"}):
            _, out = self.invoke("--route-legs")
            self.assertIn("the run is not completed", out)
            code, _ = self.invoke("--route-legs", "--current")
        self.assertEqual(0, code)
        self.assertEqual(1, len(self.github.issues["Quantum-L9/SEO-Bot"]))

    def test_a_dry_run_reads_and_writes_no_issue(self) -> None:
        code, out = self.invoke("--route-legs", "--dry-run")
        self.assertEqual(0, code)
        self.assertIn("Full suite Quantum-L9/SEO-Bot", out)
        self.assertEqual({}, self.github.issues)

    def test_an_untrusted_run_is_skipped_with_a_notice(self) -> None:
        self.run_document = run(event="pull_request")
        code, out = self.invoke()
        self.assertEqual(0, code)
        self.assertIn("is not read", out)
        self.assertEqual({}, self.github.issues)

    def test_more_than_one_page_of_jobs_is_read(self) -> None:
        self.jobs = [job(f"Job {n:03d}", "failure", "x") for n in range(101)]
        self.invoke("--dry-run")
        code, out = self.invoke("--dry-run")
        self.assertEqual(101, out.count("CI run failure"))

    def test_one_repository_that_refuses_fails_the_run_and_spares_the_rest(
        self,
    ) -> None:
        self.jobs.append(job("Plan the nightly full suite", "failure", "Resolve"))
        refuse = self.github.__call__

        def call(method: str, path: str, body: Any) -> tuple[int, Any]:
            if path.startswith("/repos/Quantum-L9/SEO-Bot/issues"):
                return 403, {"message": "Resource not accessible by integration"}
            return refuse(method, path, body)

        self.github = call  # type: ignore[assignment]
        code, out = self.invoke("--route-legs")
        self.assertEqual(1, code)
        self.assertIn("Resource not accessible by integration", out)
        self.assertIn('"opened": [1]', out)

    def test_a_missing_token_or_a_bad_repository_is_an_error(self) -> None:
        with unittest.mock.patch.dict(os.environ, {items.TOKEN_ENV: ""}):
            code, out = self.invoke()
        self.assertEqual(1, code)
        self.assertIn(items.TOKEN_ENV, out)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = items.main(
                ["run", "--repository", "not a repo", "--run-id", "7", "--creator", BOT]
            )
        self.assertEqual(1, code)

    def test_an_unreadable_run_is_an_error(self) -> None:
        self.run_document = None  # type: ignore[assignment]
        original = items._get

        def get(transport: Any, path: str) -> Any:
            raise items.ItemError(f"cannot read {path} (HTTP 404)")

        items._get = get
        self.addCleanup(setattr, items, "_get", original)
        code, out = self.invoke()
        self.assertEqual(1, code)
        self.assertIn("HTTP 404", out)


class ReadFailureTests(unittest.TestCase):
    def test_an_unlistable_repository_is_an_error(self) -> None:
        def refused(method: str, path: str, body: Any) -> tuple[int, Any]:
            return 404, {"message": "Not Found"}

        with self.assertRaisesRegex(items.ItemError, "Not Found"):
            items.existing_items(refused, CORE, BOT)
        self.assertEqual(set(), items._existing_labels(refused, CORE))
        with self.assertRaisesRegex(items.ItemError, "HTTP 404"):
            items._get(refused, "/repos/x/y")
        with self.assertRaises(items.ItemError):
            items._jobs(lambda m, p, b: (200, {"jobs": None}), CORE, 7)

    def test_a_refused_comment_or_update_is_an_error(self) -> None:
        def refused(method: str, path: str, body: Any) -> tuple[int, Any]:
            return 403, None

        with self.assertRaisesRegex(items.ItemError, "cannot comment"):
            items._comment(refused, CORE, 1, "x")
        with self.assertRaisesRegex(items.ItemError, "cannot update"):
            items._patch(refused, CORE, 1, {"state": "closed"})
        with self.assertRaises(items.ItemError):
            items.reconcile(refused, "not a repo", BOT, items.Plan())

    def test_a_long_body_is_truncated_and_keeps_its_marker(self) -> None:
        item = items.Item(
            "run", items.item_key("run", "a"), "t", "x" * (items.MAX_BODY + 50)
        )
        body = items.full_body(item)
        self.assertIn("(truncated)", body)
        self.assertIsNotNone(items.MARKER.search(body))

    def test_a_run_without_a_repository_is_refused(self) -> None:
        with self.assertRaises(items.ItemError):
            items.run_plans({"repository": {}}, [])

    def test_two_receipts_for_one_repository_are_used_by_neither(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for attempt in ("1", "2"):
                out = (
                    root
                    / f"l9-core-analyze-receipt-7-{attempt}-nightly-full-suite-quantum-l9-seo-bot"
                )
                out.mkdir()
                (out / "l9-core-analyze-receipt.json").write_text(
                    "{}", encoding="utf-8"
                )
            self.assertIsNone(items._receipt_directory(root, "Quantum-L9/SEO-Bot"))
            self.assertIsNone(
                items._receipt_directory(root / "absent", "Quantum-L9/SEO-Bot")
            )


if __name__ == "__main__":
    unittest.main()

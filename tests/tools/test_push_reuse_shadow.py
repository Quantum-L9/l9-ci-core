"""The push reuse shadow records and never proposes reuse on a doubt.

docs/receipt-reuse.md § Push reuse shadow (2026-12-29). ``decide`` proposes reuse
of ``self-ci.yml`` only for a push whose tree is its merged pull request head's
tree, whose pull-request run passed, and whose every test lane that run ran in
full on that tree; a scoped lane would run, with the complement recorded.
``self-analysis.yml`` would run while its two profiles differ. Every unreadable
or unexpected input would run with its reason. The workflow is read-only,
outside the push's own runs, and listens for the two workflows by their real
names.
"""

from __future__ import annotations

import datetime
import io
import json
import sys
import tempfile
import unittest
import urllib.parse
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import push_reuse_shadow as shadow  # noqa: E402
from receipt_reuse import ReuseRefused  # noqa: E402

CORE = "Quantum-L9/l9-ci-core"
PUSHED = "a" * 40
HEAD = "b" * 40
TREE = "c" * 40
OTHER_TREE = "d" * 40
CI = shadow.SELF_CI
ANALYSIS = shadow.SELF_ANALYSIS
UNIT = "UNIT_TEST_MODULES"
REPO = "REPO_TEST_MODULES"
NOW = datetime.datetime(2026, 12, 29, 12, tzinfo=datetime.timezone.utc)


def run(workflow: str, sha: str, event: str, **changes: Any) -> dict[str, Any]:
    return {
        "id": 100,
        "run_attempt": 1,
        "head_sha": sha,
        "event": event,
        "path": f".github/workflows/{workflow}",
        "head_repository": {"full_name": CORE},
        "status": "completed",
        "conclusion": "success",
        "created_at": "2026-12-29T09:00:00Z",
        **changes,
    }


def selection(
    lane: str,
    selected: int,
    total: int,
    tests: tuple[int, int] | None = None,
    **changes: Any,
) -> dict[str, Any]:
    """A lane's selection as ``render_test_modules.py --select`` records it."""

    return {
        "schema": shadow.SELECTION_SCHEMA,
        "lane": lane,
        "event": "pull_request",
        "tree": TREE,
        "selected": selected,
        "total": total,
        "full": selected == total,
        "reason": "the change reaches these",
        "not_selected": [f"tests/x/test_{n}.py" for n in range(total - selected)],
        "tests_defined": (
            None if tests is None else {"selected": tests[0], "total": tests[1]}
        ),
        **changes,
    }


def archive(name: str, content: Any) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as packed:
        packed.writestr(
            name, content if isinstance(content, str) else json.dumps(content)
        )
    return data.getvalue()


class Api:
    """GitHub as the tool reads it: one merged pull request, two green runs, and
    a self-ci.yml pull-request run that ran both lanes in full."""

    def __init__(self) -> None:
        self.pulls: Any = [
            {
                "number": 816,
                "merged_at": "2026-12-29T10:00:00Z",
                "merge_commit_sha": PUSHED,
                "base": {"ref": "main", "repo": {"full_name": CORE}},
                "head": {"sha": HEAD, "repo": {"full_name": CORE}},
            }
        ]
        self.trees: dict[str, Any] = {PUSHED: TREE, HEAD: TREE}
        self.runs: dict[tuple[str, str], list[Any]] = {}
        for workflow in shadow.WORKFLOWS:
            self.runs[workflow, "pull_request"] = [run(workflow, HEAD, "pull_request")]
            self.runs[workflow, "push"] = [run(workflow, PUSHED, "push")]
        self.broken: set[str] = set()
        self.total: int | None = None
        self.selections: dict[str, Any] = {
            UNIT: selection(UNIT, 126, 126, (2379, 2379)),
            REPO: selection(REPO, 105, 105, (2700, 2700)),
        }
        self.expired: set[str] = set()

    def artifacts(self) -> list[dict[str, Any]]:
        return [
            {
                "id": 7000 + index,
                "name": f"{shadow.SELECTION_ARTIFACT_PREFIX}{lane}",
                "expired": lane in self.expired,
            }
            for index, lane in enumerate(sorted(self.selections))
        ]

    def read(self, path: str, limit: int = 0) -> bytes:
        for part in self.broken:
            if part in path:
                raise ReuseRefused(f"GitHub read failed ({path}): HTTP 502")
        number = int(path.rsplit("/", 2)[1])
        lane = sorted(self.selections)[number - 7000]
        content = self.selections[lane]
        if isinstance(content, bytes):
            return content
        return archive(f"{lane}.json", content)

    def json(self, path: str) -> Any:
        for part in self.broken:
            if part in path:
                raise ReuseRefused(f"GitHub read failed ({path}): HTTP 502")
        prefix = f"repos/{CORE}/"
        assert path.startswith(prefix), path
        rest = path[len(prefix) :]
        if rest == f"commits/{PUSHED}/pulls":
            return self.pulls
        if rest.startswith("git/commits/"):
            return {"tree": {"sha": self.trees.get(rest.rsplit("/", 1)[1])}}
        head, _, query = rest.partition("?")
        if head == "actions/runs/100/artifacts":
            return {"artifacts": self.artifacts()}
        asked = urllib.parse.parse_qs(query)
        workflow = head.split("/")[2]
        assert head == f"actions/workflows/{workflow}/runs", path
        runs = self.runs.get((workflow, asked["event"][0]), [])
        total = len(runs) if self.total is None else self.total
        return {"total_count": total, "workflow_runs": runs}


class DecisionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.api = Api()

    def decide(self, sha: str = PUSHED) -> dict[str, Any]:
        return shadow.decide(self.api, CORE, "main", sha, NOW)

    def refused(self, text: str, workflow: str = CI, code: str = "") -> dict[str, Any]:
        record = self.decide()
        self.assertIs(False, record["would_reuse"])
        decision = record["decisions"][workflow]
        self.assertEqual(shadow.WOULD_RUN, decision["decision"])
        if code:
            self.assertIn(code, decision["reason_codes"])
        self.assertTrue(
            any(text in reason for reason in record["reasons"]), record["reasons"]
        )
        return record

    def source(self, workflow: str = "self-ci.yml") -> dict[str, Any]:
        found: dict[str, Any] = self.api.runs[workflow, "pull_request"][0]
        return found

    def test_the_same_tree_a_green_run_and_full_lanes_would_reuse_self_ci(self) -> None:
        record = self.decide()
        self.assertEqual(shadow.SCHEMA, record["schema"])
        decision = record["decisions"][CI]
        self.assertEqual(shadow.WOULD_REUSE, decision["decision"])
        self.assertEqual([], decision["reason_codes"])
        self.assertEqual(set(shadow.LANES), set(decision["lanes"]))
        for lane in decision["lanes"].values():
            self.assertIs(True, lane["full"])
            self.assertIsNone(lane["refusal"])
            self.assertEqual({"modules": 0, "tests_defined": 0}, lane["complement"])
        self.assertEqual(
            {"lanes_read": 2, "modules": 0, "tests_defined": 0}, record["complement"]
        )
        # A reused self-ci.yml push would still owe Sonar its coverage.
        self.assertEqual(["sonar_coverage"], record["push_duties"])
        # The analysis profiles differ, so the push as a whole is never reused.
        self.assertIs(False, record["would_reuse"])
        self.assertEqual(
            [shadow.PROFILE_DIFFERS], record["decisions"][ANALYSIS]["reason_codes"]
        )
        self.assertEqual(1, len(record["reasons"]))
        self.assertIn("profile merge", record["reasons"][0])
        self.assertEqual(
            (TREE, TREE), (record["pushed_tree"], record["pull_request_head_tree"])
        )
        self.assertEqual(
            (816, HEAD), (record["pull_request"], record["pull_request_head"])
        )
        self.assertEqual(set(shadow.WORKFLOWS), set(record["sources"]))
        for source in record["sources"].values():
            self.assertEqual(100, source["run_id"])
            self.assertIsNone(source["refusal"])
        # Every lane named the tree it ran on, so the merge ref's tree is compared.
        self.assertEqual([shadow.NOT_COMPARED[0]], record["not_compared"])

    def test_another_tree_would_not_reuse(self) -> None:
        self.api.trees[HEAD] = OTHER_TREE
        record = self.refused(
            "the pushed tree is not the pull request head's tree",
            code=shadow.TREE_DIFFERS,
        )
        self.assertIs(False, record["same_tree"])
        # The sources are still read, so the record is complete.
        self.assertEqual(set(shadow.WORKFLOWS), set(record["sources"]))

    def test_a_source_that_did_not_pass_would_not_reuse(self) -> None:
        for state, text in (
            ({"conclusion": "failure"}, "concluded 'failure'"),
            ({"conclusion": "cancelled"}, "concluded 'cancelled'"),
            ({"conclusion": "skipped"}, "concluded 'skipped'"),
            ({"conclusion": "timed_out"}, "concluded 'timed_out'"),
            ({"conclusion": None}, "concluded None"),
            ({"status": "in_progress", "conclusion": None}, "'in_progress'"),
            ({"status": "queued", "conclusion": None}, "'queued'"),
        ):
            for workflow in shadow.WORKFLOWS:
                with self.subTest(state=state, workflow=workflow):
                    self.api = Api()
                    self.source(workflow).update(state)
                    self.refused(
                        f"{workflow}: the newest run",
                        workflow,
                        shadow.SOURCE_RUN_NOT_PASSED,
                    )
                    self.refused(text, workflow)

    def test_a_missing_source_would_not_reuse(self) -> None:
        for workflow in shadow.WORKFLOWS:
            with self.subTest(workflow=workflow):
                self.api = Api()
                self.api.runs[workflow, "pull_request"] = []
                self.refused(f"{workflow}: no pull-request run", workflow)

    def test_only_the_newest_run_counts(self) -> None:
        older = run("self-ci.yml", HEAD, "pull_request", id=90)
        newer = run("self-ci.yml", HEAD, "pull_request", id=110, conclusion="failure")
        self.api.runs["self-ci.yml", "pull_request"] = [older, newer]
        self.refused("self-ci.yml: the newest run concluded 'failure'")

    def test_a_run_of_another_head_event_file_or_fork_is_no_source(self) -> None:
        for change in (
            {"head_sha": "e" * 40},
            {"event": "push"},
            {"path": ".github/workflows/other.yml"},
            {"head_repository": {"full_name": "someone/l9-ci-core"}},
            {"head_repository": None},
        ):
            with self.subTest(change=change):
                self.api = Api()
                self.source().update(change)
                self.refused("self-ci.yml: no pull-request run")

    def test_an_old_or_undated_source_would_not_reuse(self) -> None:
        for created in ("2026-12-21T09:00:00Z", "2027-01-02T09:00:00Z", None, "soon"):
            with self.subTest(created=created):
                self.api = Api()
                self.source()["created_at"] = created
                self.refused("self-ci.yml: the newest run")

    def test_no_merged_pull_request_would_not_reuse(self) -> None:
        cases: tuple[Any, ...] = (
            [],
            [{**self.api.pulls[0], "merged_at": None}],
            [{**self.api.pulls[0], "merge_commit_sha": "f" * 40}],
            [self.api.pulls[0], {**self.api.pulls[0], "number": 817}],
            {"message": "Not Found"},
            None,
        )
        for pulls in cases:
            with self.subTest(pulls=pulls):
                self.api = Api()
                self.api.pulls = pulls
                record = self.decide()
                self.assertIs(False, record["would_reuse"])
                self.assertEqual(1, len(record["reasons"]))
                self.assertIsNone(record["pull_request"])
                self.assertEqual({}, record["sources"])
                for decision in record["decisions"].values():
                    self.assertEqual(shadow.WOULD_RUN, decision["decision"])
                    self.assertEqual([shadow.PUSH_NOT_BOUND], decision["reason_codes"])

    def test_a_pull_request_from_a_fork_would_not_reuse(self) -> None:
        self.api.pulls[0]["head"]["repo"] = {"full_name": "someone/l9-ci-core"}
        self.refused("head is not in this repository")
        self.api = Api()
        self.api.pulls[0]["head"]["repo"] = None
        self.refused("head is not in this repository")

    def test_a_pull_request_into_another_base_would_not_reuse(self) -> None:
        self.api.pulls[0]["base"]["ref"] = "release"
        self.refused("base is not main")
        self.api = Api()
        self.api.pulls[0]["base"]["repo"] = {"full_name": "someone/l9-ci-core"}
        self.refused("base is not this repository")

    def test_an_api_error_would_not_reuse(self) -> None:
        for part in (
            "/pulls",
            f"git/commits/{PUSHED}",
            f"git/commits/{HEAD}",
            "workflows/self-ci.yml/runs",
            "actions/runs/100/artifacts",
            "actions/artifacts/7000/zip",
            "actions/artifacts/7001/zip",
        ):
            with self.subTest(read=part):
                self.api = Api()
                self.api.broken = {part}
                self.refused("GitHub read failed")
        self.api = Api()
        self.api.broken = {"workflows/self-analysis.yml/runs"}
        self.refused("GitHub read failed", ANALYSIS, shadow.SOURCE_RUN_NOT_PASSED)

    def test_an_unexpected_failure_would_not_reuse(self) -> None:
        with mock.patch.object(self.api, "json", side_effect=RecursionError("deep")):
            record = self.decide()
        self.assertIs(False, record["would_reuse"])
        self.assertEqual(["RecursionError: deep"], record["reasons"])
        self.assertEqual(
            [shadow.PUSH_NOT_BOUND], record["decisions"][CI]["reason_codes"]
        )

    def test_an_unreadable_tree_or_listing_would_not_reuse(self) -> None:
        self.api.trees[HEAD] = None
        self.refused("GitHub records no tree")
        for total in (2, "1", True):
            with self.subTest(total=total):
                self.api = Api()
                self.api.total = total  # type: ignore[assignment]
                self.refused("self-ci.yml: the run list")
        self.api = Api()
        self.api.runs["self-ci.yml", "pull_request"] = ["run"]
        self.refused("self-ci.yml: the run list")
        self.api = Api()
        self.source()["id"] = "100"
        self.refused("self-ci.yml: a run of self-ci.yml has no id")

    def test_a_malformed_push_would_not_reuse(self) -> None:
        for record in (
            self.decide("main"),
            shadow.decide(self.api, CORE, "", PUSHED, NOW),
            shadow.decide(self.api, "", "main", PUSHED, NOW),
        ):
            self.assertIs(False, record["would_reuse"])
            self.assertEqual(shadow.WOULD_RUN, record["decisions"][CI]["decision"])


class ComparisonTests(unittest.TestCase):
    """What really happened is recorded beside the decision, never into it."""

    def setUp(self) -> None:
        self.api = Api()

    def build(self) -> dict[str, Any]:
        return shadow.build(self.api, CORE, "main", PUSHED, NOW)

    def push(self, workflow: str = CI) -> dict[str, Any]:
        found: dict[str, Any] = self.api.runs[workflow, "push"][0]
        return found

    def test_a_green_push_agrees(self) -> None:
        record = self.build()
        self.assertEqual(shadow.AGREES, record["decisions"][CI]["comparison"])
        self.assertEqual(
            shadow.NOT_PROPOSED, record["decisions"][ANALYSIS]["comparison"]
        )
        # The push as a whole was not proposed, so it has nothing to agree with.
        self.assertEqual(shadow.NOT_PROPOSED, record["comparison"])
        self.assertIsNone(record["agrees"])
        self.assertEqual("2026-12-29T12:00:00Z", record["recorded_at"])
        line = shadow.summary(record)
        self.assertIn("self-ci.yml would reuse (agrees)", line)
        self.assertIn("self-analysis.yml would run (profile_differs)", line)

    def test_a_failed_push_is_a_mismatch(self) -> None:
        self.push()["conclusion"] = "failure"
        record = self.build()
        self.assertEqual(shadow.WOULD_REUSE, record["decisions"][CI]["decision"])
        self.assertEqual(shadow.MISMATCH, record["decisions"][CI]["comparison"])
        self.assertIn("MISMATCH", shadow.summary(record))

    def test_another_workflows_failure_is_not_this_ones_mismatch(self) -> None:
        self.push(ANALYSIS)["conclusion"] = "failure"
        record = self.build()
        self.assertEqual(shadow.AGREES, record["decisions"][CI]["comparison"])

    def test_a_cancelled_unfinished_or_unread_push_is_named_not_compared(self) -> None:
        for state, word in (
            ({"status": "in_progress", "conclusion": None}, shadow.PUSH_RUN_UNFINISHED),
            ({"conclusion": "cancelled"}, shadow.PUSH_RUN_CANCELLED),
            ({"conclusion": "skipped"}, shadow.PUSH_RUN_UNFINISHED),
        ):
            with self.subTest(state=state):
                self.api = Api()
                self.push().update(state)
                record = self.build()
                self.assertEqual(word, record["decisions"][CI]["comparison"])
                self.assertEqual(
                    shadow.WOULD_REUSE, record["decisions"][CI]["decision"]
                )
        self.api = Api()
        self.api.runs[CI, "push"] = []
        self.assertEqual(
            shadow.PUSH_RUN_UNFINISHED, self.build()["decisions"][CI]["comparison"]
        )

    def test_agreement_keeps_its_three_answers(self) -> None:
        green = {"status": "completed", "conclusion": "success"}
        red = {"status": "completed", "conclusion": "failure"}
        gone = {"status": "completed", "conclusion": "cancelled"}
        self.assertIs(True, shadow.agreement(True, {"a": green, "b": green}))
        self.assertIs(False, shadow.agreement(True, {"a": green, "b": red}))
        self.assertIs(False, shadow.agreement(True, {"a": gone, "b": red}))
        self.assertIsNone(shadow.agreement(True, {"a": green, "b": gone}))
        self.assertIsNone(shadow.agreement(True, {}))
        self.assertIsNone(shadow.agreement(False, {"a": green}))

    def test_the_push_runs_never_change_the_decision(self) -> None:
        self.api.trees[HEAD] = OTHER_TREE
        record = self.build()
        self.assertIs(False, record["would_reuse"])
        self.assertIsNone(record["agrees"])
        self.assertEqual(shadow.NOT_PROPOSED, record["decisions"][CI]["comparison"])
        self.assertIn("self-ci.yml would run (tree_differs)", shadow.summary(record))
        self.assertEqual("success", record["actual"]["self-ci.yml"]["conclusion"])

    def test_the_command_writes_one_record_and_always_exits_zero(self) -> None:
        # The command reads the clock: date the sources an hour before it.
        recent = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
            hours=1
        )
        for workflow in shadow.WORKFLOWS:
            self.api.runs[workflow, "pull_request"][0]["created_at"] = recent.strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary.md"
            env = {
                "GITHUB_REPOSITORY": CORE,
                "PUSH_SHA": PUSHED,
                "PUSH_BRANCH": "main",
                "RUNNER_TEMP": tmp,
                "GITHUB_STEP_SUMMARY": str(summary),
                "GH_TOKEN": "",
            }
            log = io.StringIO()
            with (
                mock.patch.dict(shadow.os.environ, env, clear=True),
                mock.patch.object(shadow.receipt_reuse, "Api", return_value=self.api),
                redirect_stdout(log),
            ):
                self.assertEqual(0, shadow.main(["record"]))
            written = json.loads(
                (Path(tmp) / shadow.RECORD_DIR / shadow.RECORD_FILE).read_text("utf-8")
            )
            self.assertEqual(shadow.SCHEMA, written["schema"])
            self.assertEqual(shadow.WOULD_REUSE, written["decisions"][CI]["decision"])
            self.assertEqual(log.getvalue(), summary.read_text("utf-8"))
        for error in (ReuseRefused("why"), RecursionError("why")):
            log = io.StringIO()
            with (
                self.subTest(error=error),
                mock.patch.object(shadow, "build", side_effect=error),
                redirect_stdout(log),
            ):
                self.assertEqual(0, shadow.main(["record"]))
                self.assertIn("not recorded", log.getvalue())


class ScopeTests(unittest.TestCase):
    """A pull-request run that ran part of a lane proves no push of that lane."""

    def setUp(self) -> None:
        self.api = Api()

    def ci(self) -> dict[str, Any]:
        decision: dict[str, Any] = shadow.decide(self.api, CORE, "main", PUSHED, NOW)[
            "decisions"
        ][CI]
        return decision

    def test_a_scoped_lane_would_run_and_records_the_complement(self) -> None:
        self.api.selections[UNIT] = selection(UNIT, 102, 126, (2185, 2432))
        record = shadow.decide(self.api, CORE, "main", PUSHED, NOW)
        decision = record["decisions"][CI]
        self.assertEqual(shadow.WOULD_RUN, decision["decision"])
        self.assertEqual([shadow.SCOPED_PULL_REQUEST_RUN], decision["reason_codes"])
        lane = decision["lanes"][UNIT]
        self.assertEqual(
            (102, 126, False), (lane["selected"], lane["total"], lane["full"])
        )
        self.assertEqual({"modules": 24, "tests_defined": 247}, lane["complement"])
        # The words are live reuse's own refusal (receipt_reuse.check_scope).
        self.assertIn("scoped test phase; it proves no push", lane["detail"])
        self.assertIsNone(decision["lanes"][REPO]["refusal"])
        self.assertEqual(
            {"lanes_read": 2, "modules": 24, "tests_defined": 247}, record["complement"]
        )
        self.assertIn("left out 24 modules (247 tests", shadow.summary(record))

    def test_the_scope_rule_is_the_one_live_reuse_holds(self) -> None:
        record = shadow.decide(self.api, CORE, "main", PUSHED, NOW)
        self.assertEqual("", shadow.scope_refusal(record, UNIT, True))
        with mock.patch.object(
            shadow.receipt_reuse, "check_scope", side_effect=ReuseRefused("held")
        ) as rule:
            self.assertEqual("held", shadow.scope_refusal(record, UNIT, True))
        key, source = rule.call_args.args
        # Asked as a push asks: only a push's key carries Core's tree.
        self.assertEqual(TREE, key.core_tree)
        self.assertEqual("full", source.scope_rule)
        self.assertFalse(source.tests_deferred or source.bounded)

    def test_an_uncounted_complement_is_unknown_never_zero(self) -> None:
        self.api.selections[UNIT] = selection(UNIT, 102, 126)
        self.api.selections[REPO] = selection(REPO, 102, 105, (2728, 2760))
        record = shadow.decide(self.api, CORE, "main", PUSHED, NOW)
        lanes = record["decisions"][CI]["lanes"]
        self.assertEqual(
            {"modules": 24, "tests_defined": None}, lanes[UNIT]["complement"]
        )
        self.assertEqual({"modules": 3, "tests_defined": 32}, lanes[REPO]["complement"])
        self.assertEqual(
            {"lanes_read": 2, "modules": 27, "tests_defined": None},
            record["complement"],
        )
        self.assertIn("an unknown number of tests", shadow.summary(record))

    def test_a_selection_of_another_tree_would_run(self) -> None:
        self.api.selections[REPO] = selection(REPO, 105, 105, tree=OTHER_TREE)
        decision = self.ci()
        self.assertEqual(shadow.WOULD_RUN, decision["decision"])
        self.assertEqual([shadow.SELECTION_OTHER_TREE], decision["reason_codes"])

    def test_an_unreadable_selection_would_run(self) -> None:
        full = selection(UNIT, 126, 126)
        cases: tuple[Any, ...] = (
            b"not a zip",
            archive("other.json", full),
            archive(f"{UNIT}.json", "{"),
            archive(f"{UNIT}.json", [full]),
            {**full, "schema": "l9.test-selection/v0"},
            {**full, "lane": REPO},
            {**full, "event": "push"},
            {**full, "tree": None},
            {**full, "tree": "main"},
            {**full, "selected": 127},
            {**full, "selected": True},
            {**full, "total": 0},
            {**full, "full": "yes"},
            # It claims the whole lane and lists what it left out, or the reverse.
            {**full, "selected": 102},
            {**full, "not_selected": ["tests/x/test_0.py"]},
            {**selection(UNIT, 102, 126), "full": True},
            {**selection(UNIT, 102, 126), "not_selected": None},
        )
        for content in cases:
            with self.subTest(content=str(content)[:60]):
                self.api = Api()
                self.api.selections[UNIT] = content
                decision = self.ci()
                self.assertEqual(shadow.WOULD_RUN, decision["decision"])
                self.assertEqual(
                    [shadow.SELECTION_UNREADABLE], decision["reason_codes"]
                )
                self.assertEqual(
                    shadow.SELECTION_UNREADABLE, decision["lanes"][UNIT]["refusal"]
                )

    def test_a_missing_expired_or_repeated_selection_would_run(self) -> None:
        del self.api.selections[REPO]
        self.assertEqual([shadow.SELECTION_UNREADABLE], self.ci()["reason_codes"])
        self.api = Api()
        self.api.expired = {UNIT}
        self.assertEqual([shadow.SELECTION_UNREADABLE], self.ci()["reason_codes"])
        self.api = Api()
        twice = self.api.artifacts() + self.api.artifacts()
        with mock.patch.object(self.api, "artifacts", return_value=twice):
            self.assertEqual([shadow.SELECTION_UNREADABLE], self.ci()["reason_codes"])
        # An unread lane leaves the merge ref's tree uncompared, and says so.
        self.api = Api()
        del self.api.selections[REPO]
        record = shadow.decide(self.api, CORE, "main", PUSHED, NOW)
        self.assertEqual(list(shadow.NOT_COMPARED), record["not_compared"])
        self.assertEqual(1, record["complement"]["lanes_read"])

    def test_a_run_that_did_not_pass_has_no_selection_read(self) -> None:
        self.api.runs[CI, "pull_request"][0]["conclusion"] = "failure"
        decision = self.ci()
        self.assertEqual([shadow.SOURCE_RUN_NOT_PASSED], decision["reason_codes"])
        self.assertEqual({}, decision["lanes"])

    def test_the_analysis_profiles_are_the_workflows_own(self) -> None:
        text = (ROOT / ".github" / "workflows" / ANALYSIS).read_text(encoding="utf-8")
        self.assertIn("github.event_name == 'push' && 'merge'", text)
        self.assertIn("|| 'pr_fast' }}", text)
        self.assertEqual({"pull_request": "pr_fast", "push": "merge"}, shadow.PROFILES)
        with mock.patch.dict(shadow.PROFILES, {"push": "pr_fast"}):
            record = shadow.decide(self.api, CORE, "main", PUSHED, NOW)
        self.assertIs(True, record["would_reuse"])


#: The first day's eight pushes that a v1 record said "would reuse" (2026-12-29),
#: as their pull-request runs' logs showed them: modules run of each lane, and
#: the tests each lane ran on the pull request and on the push.
FIRST_DAY: dict[int, dict[str, tuple[int, int, tuple[int, int]]]] = {
    816: {UNIT: (125, 125, (2432, 2432)), REPO: (105, 105, (2760, 2760))},
    823: {UNIT: (125, 125, (2432, 2432)), REPO: (105, 105, (2760, 2760))},
    824: {UNIT: (125, 125, (2432, 2432)), REPO: (105, 105, (2760, 2760))},
    827: {UNIT: (126, 126, (2432, 2432)), REPO: (105, 105, (2760, 2760))},
    825: {UNIT: (102, 126, (2185, 2432)), REPO: (102, 105, (2728, 2760))},
    826: {UNIT: (102, 126, (2185, 2432)), REPO: (102, 105, (2728, 2760))},
    829: {UNIT: (102, 126, (2185, 2432)), REPO: (102, 105, (2728, 2760))},
    830: {UNIT: (102, 126, (2185, 2432)), REPO: (102, 105, (2728, 2760))},
}
SOUND = (816, 823, 824, 827)
SCOPED = (825, 826, 829, 830)


def first_day(number: int, sha: str, cancelled: bool = False) -> dict[str, Any]:
    api = Api()
    api.pulls[0]["number"] = number
    api.selections = {
        lane: selection(lane, ran, total, tests)
        for lane, (ran, total, tests) in FIRST_DAY[number].items()
    }
    if cancelled:
        api.runs[CI, "push"][0]["conclusion"] = "cancelled"
    record = shadow.build(api, CORE, "main", PUSHED, NOW)
    record["pushed_sha"] = sha
    return record


class FirstDayTests(unittest.TestCase):
    """The eight real cases: four were sound, four were scoped."""

    def test_a_full_pull_request_run_would_reuse_self_ci(self) -> None:
        for number in SOUND:
            with self.subTest(pull_request=number):
                decision = first_day(number, PUSHED)["decisions"][CI]
                self.assertEqual(shadow.WOULD_REUSE, decision["decision"])
                self.assertEqual(shadow.AGREES, decision["comparison"])

    def test_a_scoped_pull_request_run_would_run_with_its_complement(self) -> None:
        for number in SCOPED:
            with self.subTest(pull_request=number):
                record = first_day(number, PUSHED)
                decision = record["decisions"][CI]
                self.assertEqual(shadow.WOULD_RUN, decision["decision"])
                self.assertEqual(
                    [shadow.SCOPED_PULL_REQUEST_RUN], decision["reason_codes"]
                )
                self.assertEqual(shadow.NOT_PROPOSED, decision["comparison"])
                self.assertEqual(
                    {"lanes_read": 2, "modules": 27, "tests_defined": 279},
                    record["complement"],
                )


class SummaryTests(unittest.TestCase):
    """A folder of records answers how often reuse is sound and what the
    complement adds up to."""

    def records(self) -> list[dict[str, Any]]:
        out = []
        for index, number in enumerate(sorted(FIRST_DAY)):
            # #829's self-ci.yml push run was cancelled by the next push.
            out.append(first_day(number, f"{index:040x}", cancelled=number == 829))
        return out

    def test_the_first_day_adds_up(self) -> None:
        total = shadow.aggregate(self.records())
        self.assertEqual(
            (8, 8, 0), (total["records"], total["pushes"], total["unqualified"])
        )
        self.assertEqual(0, total["whole_push_would_reuse"])
        ci = total["workflows"][CI]
        self.assertEqual((4, 4, 0), (ci["would_reuse"], ci["would_run"], ci["unsound"]))
        self.assertEqual({shadow.AGREES: 4}, ci["comparison"])
        self.assertEqual({shadow.SCOPED_PULL_REQUEST_RUN: 4}, ci["would_run_by_reason"])
        analysis = total["workflows"][ANALYSIS]
        self.assertEqual({shadow.PROFILE_DIFFERS: 8}, analysis["would_run_by_reason"])
        self.assertEqual(0, analysis["would_reuse"])
        self.assertEqual(
            {"scoped_pushes": 4, "modules": 108, "tests_defined": 1116},
            total["complement"],
        )
        self.assertEqual(
            {"scoped_pushes": 4, "modules": 96, "tests_defined": 988, "uncounted": 0},
            total["complement_by_lane"][UNIT],
        )
        self.assertEqual(
            {"scoped_pushes": 4, "modules": 12, "tests_defined": 128, "uncounted": 0},
            total["complement_by_lane"][REPO],
        )
        self.assertEqual({"sonar_coverage": 4}, total["push_duties"])
        text = shadow.report(total)
        self.assertIn("self-ci.yml: would reuse 4 (agrees 4); unsound 0;", text)
        self.assertIn("would run 4 (scoped_pull_request_run 4)", text)
        self.assertIn("left out 108 modules, 1116 tests defined", text)

    def test_one_push_counts_once_by_its_most_complete_record(self) -> None:
        early = first_day(816, PUSHED)
        early["actual"][CI] = {"status": "in_progress", "conclusion": None}
        early["decisions"][CI]["comparison"] = shadow.PUSH_RUN_UNFINISHED
        late = first_day(816, PUSHED)
        late["actual"][CI]["conclusion"] = "failure"
        late["decisions"][CI]["comparison"] = shadow.MISMATCH
        for records in ([early, late], [late, early]):
            total = shadow.aggregate(records)
            self.assertEqual((2, 1), (total["records"], total["pushes"]))
            self.assertEqual({shadow.MISMATCH: 1}, total["workflows"][CI]["comparison"])
            self.assertEqual(1, total["workflows"][CI]["unsound"])

    def test_a_superseded_record_is_never_counted_as_a_reuse(self) -> None:
        old = {
            "schema": "l9.push-reuse-shadow/v1",
            "pushed_sha": PUSHED,
            "would_reuse": True,
            "agrees": True,
            "recorded_at": "2026-12-29T23:00:00Z",
            "actual": {CI: {"status": "completed"}, ANALYSIS: {"status": "completed"}},
        }
        total = shadow.aggregate([old])
        self.assertEqual((1, 1), (total["pushes"], total["unqualified"]))
        self.assertEqual(0, total["workflows"][CI]["would_reuse"])
        self.assertEqual(0, total["workflows"][CI]["would_run"])
        # This schema's record of the same push replaces it, whatever its age.
        total = shadow.aggregate([old, first_day(816, PUSHED)])
        self.assertEqual((1, 0), (total["pushes"], total["unqualified"]))
        self.assertEqual(1, total["workflows"][CI]["would_reuse"])

    def test_an_uncounted_lane_is_said(self) -> None:
        record = first_day(825, PUSHED)
        record["decisions"][CI]["lanes"][UNIT]["complement"]["tests_defined"] = None
        total = shadow.aggregate([record])
        self.assertEqual(
            {"scoped_pushes": 1, "modules": 24, "tests_defined": 0, "uncounted": 1},
            total["complement_by_lane"][UNIT],
        )

    def test_the_command_reads_a_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for index, record in enumerate(self.records()):
                folder = Path(tmp) / str(index)
                folder.mkdir()
                (folder / shadow.RECORD_FILE).write_text(json.dumps(record), "utf-8")
            (Path(tmp) / "broken.json").write_text("{", "utf-8")
            (Path(tmp) / "other.json").write_text('{"schema": "x"}', "utf-8")
            log = io.StringIO()
            with redirect_stdout(log):
                self.assertEqual(0, shadow.main(["summarize", "--records", tmp]))
            self.assertIn("8 pushes in 8 records", log.getvalue())
            self.assertIn("2 files unread", log.getvalue())
            log = io.StringIO()
            with redirect_stdout(log):
                self.assertEqual(
                    0, shadow.main(["summarize", "--records", tmp, "--json"])
                )
            self.assertEqual(
                shadow.SUMMARY_SCHEMA, json.loads(log.getvalue())["schema"]
            )
            log = io.StringIO()
            with redirect_stdout(log):
                self.assertEqual(
                    2, shadow.main(["summarize", "--records", f"{tmp}/absent"])
                )


class WorkflowTests(unittest.TestCase):
    """The shadow is outside the push's runs, read-only, and decides nothing."""

    WORKFLOWS = ROOT / ".github" / "workflows"

    def load(self, name: str) -> dict[Any, Any]:
        loaded: dict[Any, Any] = yaml.safe_load(
            (self.WORKFLOWS / name).read_text(encoding="utf-8")
        )
        return loaded

    def test_it_listens_for_the_two_workflows_by_name(self) -> None:
        workflow = self.load(Path(shadow.SHADOW_WORKFLOW).name)
        names = [self.load(name)["name"] for name in shadow.WORKFLOWS]
        self.assertEqual(
            {"workflow_run": {"workflows": names, "types": ["completed"]}},
            workflow[True],
        )
        for name in shadow.WORKFLOWS:
            self.assertIn("main", self.load(name)[True]["push"]["branches"])

    def test_it_is_read_only_and_runs_default_branch_code(self) -> None:
        text = (ROOT / shadow.SHADOW_WORKFLOW).read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        self.assertEqual({"contents": "read"}, workflow["permissions"])
        self.assertEqual(["record"], list(workflow["jobs"]))
        job = workflow["jobs"]["record"]
        self.assertEqual({"contents": "read", "actions": "read"}, job["permissions"])
        self.assertIn("workflow_run.event == 'push'", job["if"])
        self.assertIn(
            "head_branch == github.event.repository.default_branch", job["if"]
        )
        self.assertIn("head_repository.full_name == github.repository", job["if"])
        self.assertNotIn("secrets.", text)
        checkout = job["steps"][0]
        self.assertTrue(checkout["uses"].startswith("actions/checkout@"))
        self.assertEqual({"persist-credentials": False}, checkout["with"])
        record = job["steps"][1]
        self.assertIn("tools/push_reuse_shadow.py record", record["run"])
        self.assertIn("|| echo", record["run"])
        self.assertNotIn("${{", record["run"])

    def test_each_lane_job_uploads_the_selection_the_shadow_reads(self) -> None:
        jobs = self.load(CI)["jobs"]
        found = {}
        for job in jobs.values():
            steps = job.get("steps") or []
            for at, step in enumerate(steps):
                name = str((step.get("with") or {}).get("name", ""))
                if not name.startswith(shadow.SELECTION_ARTIFACT_PREFIX):
                    continue
                lane = name[len(shadow.SELECTION_ARTIFACT_PREFIX) :]
                select = steps[at - 1]
                self.assertEqual("scope", select["id"])
                self.assertIn(f"--select {lane} ", select["run"])
                target = select["env"][shadow.render_test_modules.SELECTION_RECORD_ENV]
                # The archive member the shadow opens is <lane>.json.
                self.assertTrue(target.endswith(f"/{lane}.json"), target)
                self.assertEqual(target, step["with"]["path"])
                self.assertTrue(
                    str(step["uses"]).startswith("actions/upload-artifact@")
                )
                # A source run may be seven days old; its selection must outlive it.
                self.assertGreaterEqual(
                    step["with"]["retention-days"],
                    shadow.receipt_reuse.MAX_SOURCE_AGE_DAYS,
                )
                self.assertNotIn("if", step)
                found[lane] = job
        self.assertEqual(set(shadow.LANES), set(found))

    def test_nothing_else_reads_the_shadow(self) -> None:
        own = {
            ROOT / shadow.SHADOW_WORKFLOW,
            ROOT / "tools" / "push_reuse_shadow.py",
        }
        names = ("push_reuse_shadow", "push-reuse-shadow", shadow.RECORD_FILE)
        readers = [
            path
            for folder in (".github", "tools")
            for path in sorted((ROOT / folder).rglob("*"))
            if path.is_file()
            and path not in own
            and path.suffix in {".py", ".yml", ".yaml", ".sh", ".json", ".mk"}
            and any(name in path.read_text(encoding="utf-8") for name in names)
        ]
        self.assertEqual([], readers)
        for name in ("Repo.mk", "Makefile"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertFalse(any(name in text for name in names))


if __name__ == "__main__":
    unittest.main()

"""The push reuse shadow records and never proposes reuse on a doubt.

docs/receipt-reuse.md § Push reuse shadow (2026-12-29). ``decide`` is true only
for a push whose tree is its merged pull request head's tree and whose two
pull-request runs both passed; every unreadable or unexpected input is false with
its reason. The workflow is read-only, outside the push's own runs, and listens
for the two workflows by their real names.
"""

from __future__ import annotations

import datetime
import io
import json
import sys
import tempfile
import unittest
import urllib.parse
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


class Api:
    """GitHub as the tool reads it: one merged pull request, two green runs."""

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

    def refused(self, text: str) -> dict[str, Any]:
        record = self.decide()
        self.assertIs(False, record["would_reuse"])
        self.assertTrue(
            any(text in reason for reason in record["reasons"]), record["reasons"]
        )
        return record

    def source(self, workflow: str = "self-ci.yml") -> dict[str, Any]:
        found: dict[str, Any] = self.api.runs[workflow, "pull_request"][0]
        return found

    def test_the_same_tree_and_two_green_runs_would_reuse(self) -> None:
        record = self.decide()
        self.assertIs(True, record["would_reuse"])
        self.assertEqual([], record["reasons"])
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
        self.assertEqual(list(shadow.NOT_COMPARED), record["not_compared"])

    def test_another_tree_would_not_reuse(self) -> None:
        self.api.trees[HEAD] = OTHER_TREE
        record = self.refused("the pushed tree is not the pull request head's tree")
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
                    self.refused(f"{workflow}: the newest run")
                    self.refused(text)

    def test_a_missing_source_would_not_reuse(self) -> None:
        for workflow in shadow.WORKFLOWS:
            with self.subTest(workflow=workflow):
                self.api = Api()
                self.api.runs[workflow, "pull_request"] = []
                self.refused(f"{workflow}: no pull-request run")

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
            "workflows/self-analysis.yml/runs",
        ):
            with self.subTest(read=part):
                self.api = Api()
                self.api.broken = {part}
                self.refused("GitHub read failed")

    def test_an_unexpected_failure_would_not_reuse(self) -> None:
        with mock.patch.object(self.api, "json", side_effect=RecursionError("deep")):
            record = self.decide()
        self.assertIs(False, record["would_reuse"])
        self.assertEqual(["RecursionError: deep"], record["reasons"])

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
        self.assertIs(False, self.decide("main")["would_reuse"])
        self.assertIs(
            False, shadow.decide(self.api, CORE, "", PUSHED, NOW)["would_reuse"]
        )
        self.assertIs(
            False, shadow.decide(self.api, "", "main", PUSHED, NOW)["would_reuse"]
        )


class ComparisonTests(unittest.TestCase):
    """What really happened is recorded beside the decision, never into it."""

    def setUp(self) -> None:
        self.api = Api()

    def build(self) -> dict[str, Any]:
        return shadow.build(self.api, CORE, "main", PUSHED, NOW)

    def push(self, workflow: str = "self-ci.yml") -> dict[str, Any]:
        found: dict[str, Any] = self.api.runs[workflow, "push"][0]
        return found

    def test_a_green_push_agrees(self) -> None:
        record = self.build()
        self.assertIs(True, record["would_reuse"])
        self.assertIs(True, record["agrees"])
        self.assertEqual("2026-12-29T12:00:00Z", record["recorded_at"])
        self.assertIn("agrees", shadow.summary(record))

    def test_a_failed_push_is_a_mismatch(self) -> None:
        self.push("self-analysis.yml")["conclusion"] = "failure"
        record = self.build()
        self.assertIs(True, record["would_reuse"])
        self.assertIs(False, record["agrees"])
        self.assertIn("MISMATCH", shadow.summary(record))

    def test_an_unfinished_cancelled_or_unread_push_is_not_compared(self) -> None:
        for state in (
            {"status": "in_progress", "conclusion": None},
            {"conclusion": "cancelled"},
        ):
            with self.subTest(state=state):
                self.api = Api()
                self.push().update(state)
                self.assertIsNone(self.build()["agrees"])
        self.api = Api()
        self.api.runs["self-ci.yml", "push"] = []
        self.assertIsNone(self.build()["agrees"])

    def test_the_push_runs_never_change_the_decision(self) -> None:
        self.api.trees[HEAD] = OTHER_TREE
        record = self.build()
        self.assertIs(False, record["would_reuse"])
        self.assertIsNone(record["agrees"])
        self.assertIn("would not reuse", shadow.summary(record))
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
            self.assertIs(True, written["would_reuse"])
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

"""The pull-request failure harvest records, and forwards nothing.

docs/pr-failure-harvest.md, AGENTS.md section 103 (2026-12-29). ``plan`` hands on
only completed failed pull-request and merge-queue runs, counts what a cap drops
and names a repository it could not list; ``record`` counts what the Resolver's
reduced records hold and never invents a zero; ``compare`` sets a hand
classification beside the records. The workflow calls the Resolver build-only,
with ``publish: false`` as a literal, outside every verdict.
"""

from __future__ import annotations

import datetime
import json
import re
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import nightly_sink  # noqa: E402
import pr_failure_harvest as harvest  # noqa: E402
import target_visibility  # noqa: E402

from tests.tools.test_target_visibility import reader  # noqa: E402

NOW = datetime.datetime(2026, 12, 29, 13, 23, tzinfo=datetime.timezone.utc)
PUBLIC = "Quantum-L9/public-one"
PRIVATE = "Quantum-L9/private-one"
WORKFLOW = ROOT / ".github" / "workflows" / "pr-failure-harvest.yml"
RESOLVER_WORKFLOW = (
    "Quantum-L9/l9-ci-debt-resolver/.github/workflows/resolver-feedback.yml"
)


def api_run(run_id: int, **changes: Any) -> dict[str, Any]:
    run = {
        "id": run_id,
        "run_attempt": 1,
        "event": "pull_request",
        "status": "completed",
        "conclusion": "failure",
        "head_sha": "a" * 40,
        "head_branch": "feature/secret-name",
        "path": ".github/workflows/ci.yml",
        "created_at": "2026-12-29T09:00:00Z",
    }
    run.update(changes)
    return run


def root_with(
    test: unittest.TestCase,
    config: dict[str, Any] | None = None,
    repositories: tuple[tuple[str, bool], ...] = ((PUBLIC, False), (PRIVATE, True)),
) -> Path:
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    root = Path(directory.name)
    (root / ".l9").mkdir()
    (root / ".l9" / "promotion-canary.json").write_text(
        json.dumps(
            {
                "schema": "l9.promotion-canary/v1",
                "repositories": [
                    {"repository": name, "branch": "main", "private": private}
                    for name, private in repositories
                ]
                + [
                    {
                        "repository": "Quantum-L9/canary-only",
                        "branch": "main",
                        "private": False,
                        "nightly": False,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (root / harvest.CONFIG).write_text(
        json.dumps(
            config
            or {
                "schema": harvest.CONFIG_SCHEMA,
                "kill_switch": False,
                "mode": "record",
            }
        ),
        encoding="utf-8",
    )
    return root


class Api:
    """Answers the runs listing per repository and event; records every call."""

    def __init__(self, runs: dict[str, Any]) -> None:
        self.runs = runs
        self.calls: list[tuple[str, bool, str]] = []

    def transport_for(self, repository: str, private: bool) -> Any:
        answer = self.runs.get(repository)
        if answer == "no-token":
            return None

        def call(method: str, path: str, body: Any) -> tuple[int, Any]:
            self.calls.append((repository, private, path))
            assert method == "GET" and body is None
            assert path.startswith(f"/repos/{repository}/actions/runs?")
            if isinstance(answer, int):
                return answer, None
            event = re.search(r"event=([a-z_]+)", path)
            page = re.search(r"&page=(\d+)", path)
            assert event and page
            batch = [
                run for run in answer or [] if run.get("event", "") == event.group(1)
            ]
            start = (int(page.group(1)) - 1) * harvest.PAGE_SIZE
            return 200, {"workflow_runs": batch[start : start + harvest.PAGE_SIZE]}

        return call


def planned(
    test: unittest.TestCase, runs: dict[str, Any], **options: Any
) -> tuple[dict[str, Any], dict[str, Any], Api]:
    """Plan as a private host, which may read every target, unless told otherwise."""
    api = Api(runs)
    read = reader(
        options.pop("answers", None), host_private=options.pop("host_private", True)
    )
    root = options.pop("root", None) or root_with(test)
    matrix, record = harvest.plan(
        root,
        options.pop("only", ""),
        options.pop("hours", 24),
        NOW,
        api.transport_for,
        target_visibility.Visibility("example/host", read),
        options.pop("own", None),
    )
    return matrix, record, api


def by_repository(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["repository"]: row for row in record["repositories"]}


class ModeTests(unittest.TestCase):
    def test_the_committed_declaration_is_record(self) -> None:
        self.assertEqual("record", harvest.load_mode(ROOT))
        self.assertEqual(
            {"schema": harvest.CONFIG_SCHEMA, "kill_switch": False, "mode": "record"},
            json.loads((ROOT / harvest.CONFIG).read_text(encoding="utf-8")),
        )

    def test_forward_is_refused_by_name(self) -> None:
        for kill in (False, True):
            root = root_with(
                self,
                {
                    "schema": harvest.CONFIG_SCHEMA,
                    "kill_switch": kill,
                    "mode": "forward",
                },
            )
            with self.subTest(kill_switch=kill):
                with self.assertRaisesRegex(harvest.HarvestError, "forward.*refused"):
                    harvest.load_mode(root)
                with self.assertRaisesRegex(harvest.HarvestError, "not built"):
                    planned(self, {PUBLIC: [api_run(1)]}, root=root)

    def test_the_tool_has_no_forward_mode(self) -> None:
        self.assertEqual(("off", "record"), harvest.MODES)
        self.assertNotIn(harvest.MODE_FORWARD, harvest.MODES)

    def test_an_unknown_mode_key_or_shape_is_refused(self) -> None:
        good = {"schema": harvest.CONFIG_SCHEMA, "kill_switch": False, "mode": "record"}
        for bad in (
            {**good, "mode": "publish"},
            {**good, "schema": "other/v1"},
            {**good, "kill_switch": "false"},
            {**good, "extra": 1},
            {"schema": harvest.CONFIG_SCHEMA, "mode": "record"},
            [],
        ):
            root = root_with(self)
            (root / harvest.CONFIG).write_text(json.dumps(bad), encoding="utf-8")
            with self.subTest(config=bad), self.assertRaises(harvest.HarvestError):
                harvest.load_mode(root)

    def test_the_kill_switch_and_off_plan_nothing_and_read_nothing(self) -> None:
        for config in (
            {"schema": harvest.CONFIG_SCHEMA, "kill_switch": True, "mode": "record"},
            {"schema": harvest.CONFIG_SCHEMA, "kill_switch": False, "mode": "off"},
        ):
            with self.subTest(config=config):
                matrix, record, api = planned(
                    self, {PUBLIC: [api_run(1)]}, root=root_with(self, config)
                )
                self.assertEqual({"include": []}, matrix)
                self.assertEqual("off", record["mode"])
                self.assertEqual([], record["repositories"])
                self.assertEqual([], api.calls)


class PlanTests(unittest.TestCase):
    def test_a_repositorys_own_night_harvests_itself_with_its_own_token(self) -> None:
        # AGENTS.md §113: Core's list, beside it, is not read.
        own = {"repository": "example/host", "branch": "main", "private": False}
        for host_private in (True, False):
            with self.subTest(host_private=host_private):
                matrix, record, api = planned(
                    self,
                    {"example/host": [api_run(1)], PUBLIC: [api_run(2)]},
                    own=own,
                    host_private=host_private,
                )
                self.assertEqual(["1"], [leg["run_id"] for leg in matrix["include"]])
                self.assertEqual(["example/host"], list(by_repository(record)))
                self.assertEqual(
                    {("example/host", False)}, {call[:2] for call in api.calls}
                )

    def test_only_completed_failed_pull_request_and_merge_queue_runs(self) -> None:
        matrix, record, _ = planned(
            self,
            {
                PUBLIC: [
                    api_run(1),
                    api_run(2, event="merge_group", run_attempt=3),
                    api_run(3, conclusion="cancelled"),
                    api_run(4, conclusion="success"),
                    api_run(5, status="in_progress", conclusion=None),
                    api_run(6, conclusion="timed_out"),
                    api_run(7, conclusion="startup_failure"),
                    api_run(8, head_sha="short"),
                    api_run(9, created_at="2026-12-27T09:00:00Z"),
                    api_run(10, run_attempt=0),
                ],
                PRIVATE: [],
            },
        )
        self.assertEqual(
            [("1", 1), ("2", 3)],
            sorted((leg["run_id"], leg["attempt"]) for leg in matrix["include"]),
        )
        row = by_repository(record)[PUBLIC]
        self.assertEqual(("harvested", 2, 2, 0), _counts(row))
        self.assertEqual(
            {"pull_request", "merge_group"}, {r["event"] for r in row["runs"]}
        )

    def test_a_push_or_scheduled_run_the_api_returns_anyway_is_dropped(self) -> None:
        api = Api({})
        for event in ("push", "schedule", "workflow_dispatch", "pull_request_target"):
            with self.subTest(event=event):
                self.assertIsNone(
                    harvest._planned_run(
                        api_run(1, event=event), "2026-12-28T00:00:00Z"
                    )
                )
        self.assertEqual([], api.calls)

    def test_the_listing_asks_for_failures_of_both_events_in_the_window(self) -> None:
        _, record, api = planned(self, {PUBLIC: [], PRIVATE: []}, hours=6)
        self.assertEqual("2026-12-29T07:23:00Z", record["window"]["since"])
        paths = [path for repository, _, path in api.calls if repository == PUBLIC]
        self.assertEqual(2, len(paths))
        for path, event in zip(paths, harvest.EVENTS, strict=True):
            self.assertIn(f"event={event}&status=failure", path)
            self.assertIn("created=%3E%3D2026-12-29T07:23:00Z", path)

    def test_a_run_is_planned_once_at_the_attempt_the_api_reports(self) -> None:
        # The runs API reports a run at its latest attempt; a listing that
        # repeats it (two pages, two events) still plans it once.
        matrix, _, _ = planned(
            self, {PUBLIC: [api_run(1, run_attempt=4), api_run(1, run_attempt=4)]}
        )
        self.assertEqual(
            [("1", 4)], [(row["run_id"], row["attempt"]) for row in matrix["include"]]
        )

    def test_the_matrix_row_is_the_declared_shape(self) -> None:
        matrix, _, _ = planned(self, {PUBLIC: [api_run(11)], PRIVATE: [api_run(12)]})
        rows = {leg["repository"]: leg for leg in matrix["include"]}
        self.assertEqual(
            {
                "repository": PUBLIC,
                "slug": "quantum-l9-public-one",
                "run_id": "11",
                "attempt": 1,
                "workflow_path": ".github/workflows/ci.yml",
                "head_sha": "a" * 40,
                "private": False,
            },
            rows[PUBLIC],
        )
        # A private repository's workflow file name is not carried.
        self.assertEqual("", rows[PRIVATE]["workflow_path"])
        self.assertTrue(rows[PRIVATE]["private"])
        # run-id is a string input of the called workflow, attempt-number a number.
        self.assertIsInstance(rows[PUBLIC]["run_id"], str)
        self.assertIsInstance(rows[PUBLIC]["attempt"], int)

    def test_no_branch_name_reaches_the_matrix_or_the_plan_record(self) -> None:
        matrix, record, _ = planned(self, {PUBLIC: [api_run(1)], PRIVATE: [api_run(2)]})
        self.assertNotIn("secret-name", json.dumps([matrix, record]))
        self.assertNotIn("workflow_path", json.dumps(record))

    def test_each_repository_is_read_with_its_declared_token(self) -> None:
        _, _, api = planned(self, {PUBLIC: [], PRIVATE: []})
        self.assertEqual(
            {(PUBLIC, False), (PRIVATE, True)}, {(r, p) for r, p, _ in api.calls}
        )
        env = {harvest.PUBLIC_TOKEN_ENV: "public", harvest.PRIVATE_TOKEN_ENV: ""}
        self.assertIsNotNone(harvest.env_transports(env)(PUBLIC, False))
        self.assertIsNone(harvest.env_transports(env)(PRIVATE, True))

    def test_the_cap_keeps_the_newest_and_counts_what_it_drops(self) -> None:
        runs = [
            api_run(100 + n, created_at=f"2026-12-29T{n // 60:02d}:{n % 60:02d}:00Z")
            for n in range(harvest.PER_REPOSITORY_CAP + 7)
        ]
        matrix, record, _ = planned(self, {PUBLIC: runs, PRIVATE: []})
        row = by_repository(record)[PUBLIC]
        self.assertEqual(
            ("harvested", len(runs), harvest.PER_REPOSITORY_CAP, 7), _counts(row)
        )
        kept = [int(leg["run_id"]) for leg in matrix["include"]]
        self.assertEqual(sorted(kept, reverse=True), kept)
        self.assertEqual(100 + len(runs) - 1, kept[0])
        self.assertEqual(
            {str(100 + n) for n in range(7)}, {d["run_id"] for d in row["dropped"]}
        )
        self.assertEqual({"per_repository_cap"}, {d["reason"] for d in row["dropped"]})

    def test_the_total_cap_takes_every_repositorys_newest_first(self) -> None:
        names = tuple((f"Quantum-L9/r{n}", False) for n in range(6))
        runs = {
            name: [
                api_run(1000 * (index + 1) + n, created_at=f"2026-12-29T09:{n:02d}:00Z")
                for n in range(harvest.PER_REPOSITORY_CAP)
            ]
            for index, (name, _) in enumerate(names)
        }
        matrix, record, _ = planned(self, runs, root=root_with(self, None, names))
        self.assertEqual(harvest.TOTAL_CAP, len(matrix["include"]))
        self.assertLessEqual(harvest.TOTAL_CAP, 256)
        rows = by_repository(record)
        self.assertEqual(
            6 * harvest.PER_REPOSITORY_CAP,
            sum(row["planned"] + row["dropped_by_cap"] for row in rows.values()),
        )
        # No repository is starved by an earlier one.
        self.assertTrue(all(row["planned"] >= 16 for row in rows.values()))
        dropped = [d for row in rows.values() for d in row["dropped"]]
        self.assertEqual({"total_cap"}, {d["reason"] for d in dropped})

    def test_an_unreadable_repository_is_not_harvested_never_zero(self) -> None:
        for answer, reason in (
            (403, "http_403"),
            (404, "http_404"),
            (0, "network"),
            ("no-token", "no_token"),
        ):
            with self.subTest(answer=answer):
                matrix, record, _ = planned(
                    self, {PUBLIC: [api_run(1)], PRIVATE: answer}
                )
                row = by_repository(record)[PRIVATE]
                self.assertEqual(
                    {
                        "repository": PRIVATE,
                        "private": True,
                        "state": "not_harvested",
                        "reason": reason,
                    },
                    row,
                )
                # The other repository is still harvested.
                self.assertEqual(
                    [PUBLIC], [row["repository"] for row in matrix["include"]]
                )

    def test_a_public_host_reads_plans_and_names_public_repositories_only(
        self,
    ) -> None:
        for declared, answers in (
            (True, {}),
            (False, {PRIVATE: (404, None)}),
        ):
            with self.subTest(declared_private=declared):
                matrix, record, api = planned(
                    self,
                    {PUBLIC: [api_run(1)], PRIVATE: [api_run(2)]},
                    root=root_with(self, None, ((PUBLIC, False), (PRIVATE, declared))),
                    host_private=False,
                    answers=answers,
                )
                self.assertEqual({PUBLIC}, {name for name, _, _ in api.calls})
                self.assertNotIn("private-one", json.dumps([matrix, record]))
                self.assertEqual(1, record["targets_omitted"])
                # The nightly record says it covers less than the declared set.
                night = harvest.record(record, [], [])
                self.assertEqual(1, night["targets_omitted"])
                self.assertIs(False, night["complete"])

    def test_an_unexpected_listing_is_not_harvested(self) -> None:
        def transport(method: str, path: str, body: Any) -> tuple[int, Any]:
            return 200, {"message": "something else"}

        self.assertEqual(
            (None, "unexpected_response"),
            harvest.list_failed_runs(transport, PUBLIC, "2026-12-28T00:00:00Z"),
        )

    def test_a_listing_longer_than_the_pages_read_is_not_passed_off_as_whole(
        self,
    ) -> None:
        runs = [api_run(n + 1) for n in range(harvest.PAGE_SIZE * harvest.PAGES)]
        _, record, _ = planned(self, {PUBLIC: runs, PRIVATE: []})
        self.assertEqual(
            ("not_harvested", "too_many_runs_to_list"),
            (
                by_repository(record)[PUBLIC]["state"],
                by_repository(record)[PUBLIC]["reason"],
            ),
        )

    def test_the_set_is_the_nightly_set_and_one_repository_narrows_it(self) -> None:
        _, record, _ = planned(self, {})
        self.assertEqual({PUBLIC, PRIVATE}, set(by_repository(record)))
        _, record, _ = planned(self, {}, only=PRIVATE.lower())
        self.assertEqual({PRIVATE}, set(by_repository(record)))
        for refused in ("Quantum-L9/not-declared", "Quantum-L9/canary-only"):
            with self.subTest(refused), self.assertRaises(harvest.HarvestError):
                planned(self, {}, only=refused)

    def test_the_real_set_is_nightly_sinks_own(self) -> None:
        _, record, _ = planned(self, {}, root=ROOT)
        self.assertEqual(
            [entry["repository"] for entry in nightly_sink.nightly_entries(ROOT, "")],
            [row["repository"] for row in record["repositories"]],
        )

    def test_hours_are_bounded(self) -> None:
        for bad in (0, -1, harvest.MAX_HOURS + 1, True):
            with self.subTest(hours=bad), self.assertRaises(harvest.HarvestError):
                planned(self, {}, hours=bad)
        for text in ("", "0", "1.5", "24h", "-3", "1000"):
            with self.subTest(text=text), self.assertRaises(harvest.HarvestError):
                harvest._hours(text)
        self.assertEqual(24, harvest._hours(" 24 "))


def _counts(row: dict[str, Any]) -> tuple[Any, ...]:
    return (row["state"], row["failed_runs"], row["planned"], row["dropped_by_cap"])


class PlanCommandTests(unittest.TestCase):
    def output_of(self, matrix: dict[str, Any]) -> dict[str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "output"
            with (
                unittest.mock.patch.object(
                    harvest, "plan", return_value=(matrix, _plan_record([]))
                ),
                unittest.mock.patch.dict(
                    harvest.os.environ, {"GITHUB_OUTPUT": str(target)}
                ),
            ):
                code = harvest.main(["plan", "--output", str(Path(tmp) / "plan.json")])
            self.assertEqual(0, code)
            self.assertEqual(
                harvest.PLAN_SCHEMA,
                json.loads((Path(tmp) / "plan.json").read_text())["schema"],
            )
            return dict(
                line.split("=", 1) for line in target.read_text().splitlines() if line
            )

    def test_nothing_planned_is_an_empty_string_the_job_guard_reads(self) -> None:
        # GitHub refuses a matrix with no entries, so the output is "" and the
        # harvest job is skipped by its `if:`, as in nightly-sink.yml.
        self.assertEqual("", self.output_of({"include": []})["matrix"])
        job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["harvest"]
        self.assertEqual("needs.plan.outputs.matrix != ''", job["if"])

    def test_a_planned_matrix_is_one_line_of_json(self) -> None:
        leg = {"repository": PUBLIC, "run_id": "1", "attempt": 1}
        output = self.output_of({"include": [leg]})["matrix"]
        self.assertEqual({"include": [leg]}, json.loads(output))


# --- record -----------------------------------------------------------------------


def event(
    n: int, category: str = "test_failure", fingerprint: int = 0
) -> dict[str, Any]:
    return {
        "event_id": f"feedback_event_{n:064x}",
        "event_type": "resolution_observed",
        "fingerprint": f"failure_{(fingerprint or n):064x}",
        "category": category,
        "confidence_bucket": "high",
        "terminal_state": "not_attempted",
        "validation_result": "not_run",
        "finding_count": 0,
        "contract_count": 0,
        "entity_count": 2,
        "related_test_count": 1,
        "limitation_count": 0,
    }


def built_record(
    repository: str,
    run_id: str,
    events: list[dict[str, Any]],
    state: str | None = "evidence_ready",
    attempt: int = 1,
) -> dict[str, Any]:
    return {
        "schema": harvest.BUILT_SCHEMA,
        "published": False,
        "target": {"repository": repository, "run_id": run_id, "run_attempt": attempt},
        "acquisition": {"terminal_state": state, "bundle_count": len(events)},
        "sdk_evidence": {"status": "absent", "reason": "no_analysis_run"},
        "event_count": len(events),
        "events": events,
    }


def _plan_record(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema": harvest.PLAN_SCHEMA,
        "mode": "record",
        "forwarded": False,
        "window": {
            "since": "2026-12-28T13:23:00Z",
            "until": "2026-12-29T13:23:00Z",
            "hours": 24,
        },
        "caps": {"per_repository": 25, "total": 100},
        "repositories": rows,
    }


def harvested_row(
    repository: str, run_ids: list[str], dropped: list[str] | None = None
) -> dict[str, Any]:
    dropped = dropped or []
    return {
        "repository": repository,
        "private": False,
        "state": "harvested",
        "failed_runs": len(run_ids) + len(dropped),
        "planned": len(run_ids),
        "dropped_by_cap": len(dropped),
        "runs": [{"run_id": r, "attempt": 1, "event": "pull_request"} for r in run_ids],
        "dropped": [{"run_id": r, "reason": "per_repository_cap"} for r in dropped],
    }


def leg(repository: str, run_id: str, conclusion: str) -> dict[str, Any]:
    name = harvest.LEG_NAME.format(slug=harvest.slug_of(repository), run_id=run_id)
    return {"name": f"{name} / Publish failure feedback", "conclusion": conclusion}


def stored(test: unittest.TestCase, records: list[dict[str, Any]]) -> Path:
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    for index, record in enumerate(records):
        folder = Path(directory.name) / f"resolver-feedback-built-{index}"
        folder.mkdir()
        (folder / "record.json").write_text(json.dumps(record), encoding="utf-8")
    return Path(directory.name)


class RecordTests(unittest.TestCase):
    def night(self) -> dict[str, Any]:
        plan_record = _plan_record(
            [
                harvested_row(PUBLIC, ["1", "2", "3", "4", "5"], dropped=["9"]),
                {
                    "repository": PRIVATE,
                    "private": True,
                    "state": "not_harvested",
                    "reason": "http_403",
                },
            ]
        )
        built, refused = harvest.read_built_directory(
            stored(
                self,
                [
                    built_record(
                        PUBLIC,
                        "1",
                        [event(1), event(2, "lint_failure"), event(3)],
                    ),
                    built_record(PUBLIC, "2", [], "insufficient_log_evidence"),
                    built_record(PUBLIC, "3", [], "remote_operation_failed"),
                    built_record(PUBLIC, "4", [], None),
                    # Another run's record never counts for a planned one.
                    built_record(PUBLIC, "77", [event(7)]),
                ],
            )
        )
        self.assertEqual(0, refused)
        jobs = [
            leg(PUBLIC, "1", "success"),
            leg(PUBLIC, "2", "failure"),
            leg(PUBLIC, "3", "failure"),
            leg(PUBLIC, "4", "failure"),
            leg(PUBLIC, "5", "failure"),
        ]
        return harvest.record(
            plan_record, built, jobs, generated_at="2026-12-29T14:00:00Z"
        )

    def test_counts_by_category_per_repository_and_in_total(self) -> None:
        night = self.night()
        row = night["repositories"][0]
        self.assertEqual(
            (6, 5, 1, 3, 1),
            (
                row["failed_runs_seen"],
                row["runs_handed_on"],
                row["runs_built"],
                row["events_built"],
                row["dropped_by_cap"],
            ),
        )
        self.assertEqual(
            {"lint_failure": 1, "test_failure": 2}, row["events_by_category"]
        )
        self.assertEqual(row["events_by_category"], night["events_by_category"])
        self.assertEqual(
            {
                "repositories_harvested": 1,
                "repositories_not_harvested": 1,
                "failed_runs_seen": 6,
                "runs_handed_on": 5,
                "runs_built": 1,
                "runs_not_built": 4,
                "events_built": 3,
                "dropped_by_cap": 1,
            },
            night["totals"],
        )
        self.assertEqual(harvest.RECORD_SCHEMA, night["schema"])
        self.assertIs(False, night["forwarded"])

    def test_every_leg_that_built_nothing_states_why(self) -> None:
        row = self.night()["repositories"][0]
        self.assertEqual(
            [
                {"run_id": "2", "reason": "acquisition_insufficient_log_evidence"},
                {"run_id": "3", "reason": "acquisition_remote_operation_failed"},
                {"run_id": "4", "reason": "acquisition_without_report"},
                {"run_id": "5", "reason": "leg_failure_without_record"},
            ],
            row["not_built"],
        )
        states = {run["run_id"]: (run["state"], run["leg"]) for run in row["runs"]}
        self.assertEqual(("built", "success"), states["1"])
        self.assertEqual(("not_built", "failure"), states["5"])

    def test_a_repository_that_was_not_harvested_has_no_counts(self) -> None:
        night = self.night()
        self.assertEqual(
            {"repository": PRIVATE, "state": "not_harvested", "reason": "http_403"},
            night["repositories"][1],
        )
        self.assertIs(False, night["complete"])

    def test_evidence_without_an_event_and_a_leg_that_never_ran(self) -> None:
        plan_record = _plan_record([harvested_row(PUBLIC, ["1", "2"])])
        night = harvest.record(
            plan_record,
            [harvest.read_built(_one(self, built_record(PUBLIC, "1", [])))],
            [],
        )
        self.assertEqual(
            [
                {"run_id": "1", "reason": "evidence_ready_but_no_event_built"},
                {"run_id": "2", "reason": "leg_not_run_without_record"},
            ],
            night["repositories"][0]["not_built"],
        )
        self.assertIs(True, night["complete"])

    def test_unread_legs_are_unknown_and_the_record_says_so(self) -> None:
        night = harvest.record(_plan_record([harvested_row(PUBLIC, ["1"])]), [], None)
        self.assertEqual("unknown", night["repositories"][0]["runs"][0]["leg"])
        self.assertEqual(
            "leg_unknown_without_record",
            night["repositories"][0]["not_built"][0]["reason"],
        )
        self.assertIs(False, night["legs_read"])
        self.assertIs(False, night["complete"])
        self.assertIn("could not be read", harvest.summary(night))

    def test_another_attempts_record_is_not_this_runs(self) -> None:
        plan_record = _plan_record([harvested_row(PUBLIC, ["1"])])
        other = harvest.read_built(
            _one(self, built_record(PUBLIC, "1", [event(1)], attempt=2))
        )
        night = harvest.record(plan_record, [other], [leg(PUBLIC, "1", "success")])
        self.assertEqual(0, night["totals"]["events_built"])

    def test_a_reduced_record_off_its_contract_shape_is_refused_whole(self) -> None:
        good = built_record(PUBLIC, "1", [event(1)])
        self.assertIsNotNone(harvest.read_built(_one(self, good)))
        bad_event = dict(event(1), category="Test failure in src/secret/path.py")
        for bad in (
            dict(good, schema="other/v1"),
            dict(good, published=True),
            dict(good, target={**good["target"], "repository": "not a repository"}),
            dict(good, target={**good["target"], "run_id": "1; rm"}),
            dict(good, acquisition={"terminal_state": "Bad State"}),
            dict(good, events=[bad_event]),
            dict(good, events=[dict(event(1), event_id="feedback_event_1")]),
            dict(good, events=[dict(event(1), fingerprint="x")]),
            dict(good, events=[dict(event(1), entity_count=-1)]),
            dict(good, events=[dict(event(1), entity_count=True)]),
            dict(good, events=[{k: v for k, v in event(1).items() if k != "category"}]),
            ["not", "an", "object"],
        ):
            with self.subTest(bad=str(bad)[:60]):
                self.assertIsNone(harvest.read_built(_one(self, bad)))
        _, refused = harvest.read_built_directory(
            stored(self, [good, dict(good, published=True)])
        )
        self.assertEqual(1, refused)

    def test_only_the_closed_fields_of_a_reduced_record_are_copied(self) -> None:
        raw = built_record(
            PUBLIC, "1", [dict(event(1), log_excerpt="boom at /src/x.py")]
        )
        raw["head_branch"] = "feature/secret-name"
        built = harvest.read_built(_one(self, raw))
        assert built is not None
        night = harvest.record(
            _plan_record([harvested_row(PUBLIC, ["1"])]),
            [built],
            [leg(PUBLIC, "1", "success")],
        )
        text = json.dumps(night)
        for absent in ("boom", "/src/x.py", "secret-name", "sdk_evidence"):
            self.assertNotIn(absent, text)
        self.assertEqual(
            {"event_id", "fingerprint", *harvest.EVENT_NAMES, *harvest.COUNTS},
            set(night["repositories"][0]["runs"][0]["events"][0]),
        )

    def test_the_summary_names_every_repository_and_reason(self) -> None:
        text = harvest.summary(self.night())
        self.assertIn("nothing is forwarded", text)
        self.assertIn(f"| {PUBLIC} | 6 | 5 | 1 | 3 |", text)
        self.assertIn("acquisition_insufficient_log_evidence (1)", text)
        self.assertIn(f"| {PRIVATE} | not harvested: http_403 |", text)
        self.assertIn("lint_failure 1, test_failure 2", text)

    def test_the_worst_conclusion_of_a_legs_jobs_is_the_legs(self) -> None:
        name = harvest.LEG_NAME.format(slug="s", run_id="1")
        jobs = [
            {"name": f"{name} / a", "conclusion": "success"},
            {"name": f"{name} / b", "conclusion": "failure"},
            {"name": f"{name}0 / other run", "conclusion": "cancelled"},
        ]
        self.assertEqual("failure", harvest.leg_conclusion(jobs, name))
        self.assertEqual("success", harvest.leg_conclusion(jobs[:1], name))
        # In a repository's own night the calling jobs' names come first (§113).
        hosted = [{**job, "name": f"night / harvest / {job['name']}"} for job in jobs]
        self.assertEqual("failure", harvest.leg_conclusion(hosted, name))
        self.assertEqual("not_run", harvest.leg_conclusion(hosted, name + "9"))
        self.assertEqual("not_run", harvest.leg_conclusion([], name))
        self.assertEqual("unknown", harvest.leg_conclusion(None, name))

    def test_the_record_command_writes_one_file_and_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "plan.json").write_text(
                json.dumps(_plan_record([harvested_row(PUBLIC, ["1"])])),
                encoding="utf-8",
            )
            with unittest.mock.patch.dict(
                harvest.os.environ,
                {"GITHUB_STEP_SUMMARY": str(base / "summary.md")},
            ):
                harvest.os.environ.pop(harvest.PUBLIC_TOKEN_ENV, None)
                code = harvest.main(
                    [
                        "record",
                        "--plan",
                        str(base / "plan.json"),
                        "--built",
                        str(base / "missing"),
                        "--output",
                        str(base / "out" / "record.json"),
                    ]
                )
            self.assertEqual(0, code)
            night = json.loads((base / "out" / "record.json").read_text())
            self.assertEqual(1, night["totals"]["runs_not_built"])
            self.assertIn(PUBLIC, (base / "summary.md").read_text())

    def test_the_record_command_refuses_a_missing_plan(self) -> None:
        self.assertEqual(
            1,
            harvest.main(
                ["record", "--plan", "/nonexistent/plan.json", "--built", "."]
            ),
        )


def _one(test: unittest.TestCase, data: Any) -> Path:
    return stored(test, [data]) / "resolver-feedback-built-0" / "record.json"


# --- compare ----------------------------------------------------------------------


class CompareTests(unittest.TestCase):
    def records(self) -> list[dict[str, Any]]:
        def night(stamp: str, runs: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
            plan_record = _plan_record(
                [harvested_row(PUBLIC, list(runs), dropped=["90"])]
            )
            built = [
                harvest.read_built(_one(self, built_record(PUBLIC, run_id, events)))
                for run_id, events in runs.items()
            ]
            jobs = [leg(PUBLIC, run_id, "success") for run_id in runs]
            return harvest.record(plan_record, built, jobs, generated_at=stamp)

        return [
            night(
                "2026-12-29T14:00:00Z",
                {
                    "1": [event(1, "test_failure")],
                    "2": [event(2, "infrastructure")],
                    "3": [event(3, "lint_failure")],
                    "4": [event(4, "code_scanning_ratchet")],
                    "5": [],
                    "6": [event(6, "unsupported")],
                    "7": [event(7, "test_failure")],
                },
            ),
            # The same failure seen again the next day: same fingerprint, new id.
            night(
                "2026-12-30T14:00:00Z",
                {"8": [event(80, "test_failure", fingerprint=1)]},
            ),
        ]

    def test_the_mapping_covers_every_hand_class_and_only_resolver_categories(
        self,
    ) -> None:
        self.assertEqual(
            {"real defect", "flake", "infrastructure", "policy gate"},
            set(harvest.CLASS_CATEGORIES),
        )
        self.assertEqual(set(harvest.CLASS_CATEGORIES), set(harvest.UNDECIDABLE))
        self.assertEqual(11, len(harvest.CATEGORIES))
        for name in harvest.CLASS_CATEGORIES:
            self.assertLessEqual(harvest.CLASS_CATEGORIES[name], harvest.CATEGORIES)
            self.assertLessEqual(harvest.UNDECIDABLE[name], harvest.CATEGORIES)
            self.assertFalse(harvest.CLASS_CATEGORIES[name] & harvest.UNDECIDABLE[name])
        covered = frozenset().union(*harvest.CLASS_CATEGORIES.values())
        self.assertEqual(harvest.CATEGORIES - {"unsupported"}, covered)

    def test_agreement(self) -> None:
        for hand, categories, expected in (
            ("real defect", ["test_failure"], "agree"),
            ("real defect", ["infrastructure"], "disagree"),
            ("real defect", ["unsupported"], "undecidable"),
            ("flake", ["infrastructure"], "agree"),
            ("flake", ["test_failure"], "undecidable"),
            ("flake", ["lint_failure"], "disagree"),
            ("infrastructure", ["infrastructure", "test_failure"], "agree"),
            ("infrastructure", ["dependency"], "disagree"),
            ("policy gate", ["code_scanning_ratchet"], "agree"),
            ("policy gate", ["security_failure"], "agree"),
            ("policy gate", ["test_failure"], "disagree"),
            ("mystery", ["test_failure"], "unknown_class"),
        ):
            with self.subTest(hand=hand, categories=categories):
                self.assertEqual(expected, harvest.agreement(hand, categories))

    def test_each_classified_run_is_harvested_or_says_why_not(self) -> None:
        classification = [
            {"run_id": "1", "class": "real defect"},
            {"run_id": "2", "class": "real defect"},
            {"run_id": "3", "class": "flake"},
            {"run_id": "4", "class": "policy gate"},
            {"run_id": "5", "class": "real defect"},
            {"run_id": "6", "class": "infrastructure"},
            {"run_id": "90", "class": "flake"},
            {"run_id": "404", "class": "flake"},
            {"run_id": "7", "class": "mystery"},
        ]
        report = harvest.compare(classification, self.records())
        rows = {row["run_id"]: row for row in report["runs"]}
        self.assertEqual(
            {
                "1": "agree",
                "2": "disagree",
                "3": "disagree",
                "4": "agree",
                "5": "not_harvested",
                "6": "undecidable",
                "90": "not_harvested",
                "404": "not_harvested",
                "7": "unknown_class",
            },
            {run_id: row["agreement"] for run_id, row in rows.items()},
        )
        self.assertEqual("evidence_ready_but_no_event_built", rows["5"]["reason"])
        self.assertEqual("per_repository_cap", rows["90"]["reason"])
        self.assertEqual("not_in_any_record", rows["404"]["reason"])
        self.assertEqual(["infrastructure"], rows["2"]["categories"])
        self.assertEqual(
            {
                "agree": 2,
                "disagree": 2,
                "undecidable": 1,
                "unknown_class": 1,
                "not_harvested": 3,
            },
            report["totals"],
        )
        self.assertEqual(["2", "3"], [row["run_id"] for row in report["disagreements"]])
        self.assertEqual((2, 9), (report["records"], report["classified_runs"]))

    def test_one_fingerprint_with_two_event_ids_is_listed(self) -> None:
        report = harvest.compare([], self.records())
        self.assertEqual(
            [
                {
                    "fingerprint": f"failure_{1:064x}",
                    "event_ids": [
                        f"feedback_event_{1:064x}",
                        f"feedback_event_{80:064x}",
                    ],
                    "run_ids": ["1", "8"],
                }
            ],
            report["duplicate_fingerprints"],
        )

    def test_the_same_event_recorded_twice_is_not_a_duplicate(self) -> None:
        nights = self.records()
        self.assertEqual(
            1, len(harvest.compare([], [*nights, nights[0]])["duplicate_fingerprints"])
        )

    def test_the_tsv_and_the_record_directory_are_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "hand.tsv").write_text(
                "repository\trun_id\tclass\tnote\n"
                f"{PUBLIC}\t1\tReal_Defect\tx\n{PUBLIC}\t2\t policy-gate \ty\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [
                    {"run_id": "1", "class": "real defect"},
                    {"run_id": "2", "class": "policy gate"},
                ],
                harvest.read_classification(base / "hand.tsv"),
            )
            (base / "records" / "a").mkdir(parents=True)
            for index, night in enumerate(reversed(self.records())):
                (base / "records" / "a" / f"{index}.json").write_text(json.dumps(night))
            (base / "records" / "other.json").write_text('{"schema": "x"}')
            (base / "records" / "broken.json").write_text("{")
            found = harvest.read_records(base / "records")
            self.assertEqual(
                ["2026-12-29T14:00:00Z", "2026-12-30T14:00:00Z"],
                [night["generated_at"] for night in found],
            )
            code = harvest.main(
                [
                    "compare",
                    "--classification",
                    str(base / "hand.tsv"),
                    "--records",
                    str(base / "records"),
                    "--output",
                    str(base / "report.json"),
                ]
            )
            self.assertEqual(0, code)
            report = json.loads((base / "report.json").read_text())
            self.assertEqual(
                {"1": "agree", "2": "disagree"},
                {r["run_id"]: r["agreement"] for r in report["runs"]},
            )

    def test_a_tsv_without_the_columns_or_with_a_bad_run_id_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for text in ("run\tclass\n1\tflake\n", "run_id\tclass\nabc\tflake\n"):
                path = Path(tmp) / "hand.tsv"
                path.write_text(text, encoding="utf-8")
                with self.subTest(text=text), self.assertRaises(harvest.HarvestError):
                    harvest.read_classification(path)


# --- workflow ---------------------------------------------------------------------


def publish_is_literal_false(text: str) -> bool:
    """True only when the one ``publish:`` of the workflow is the bare word false."""
    lines = re.findall(r"(?m)^\s*publish:.*$", text)
    value = yaml.safe_load(text)["jobs"]["harvest"]["with"].get("publish")
    return lines == ["      publish: false"] and value is False


def triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    # PyYAML reads the bare key `on` as the boolean True.
    found = workflow.get(True, workflow.get("on"))
    assert isinstance(found, dict)
    return found


class WorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.workflow = yaml.safe_load(self.text)
        self.jobs = self.workflow["jobs"]
        self.call = self.jobs["harvest"]

    def test_publish_is_the_literal_false(self) -> None:
        # Parsed and in the source text: not a string, not an expression, once.
        self.assertIs(False, self.call["with"]["publish"])
        self.assertTrue(publish_is_literal_false(self.text))
        self.assertEqual(
            1, len(re.findall(r"(?m)^\s*uses:.*resolver-feedback\.yml@", self.text))
        )

    def test_a_publish_expression_or_true_would_fail_this_test(self) -> None:
        line = "      publish: false\n"
        self.assertEqual(1, self.text.count(line))
        for bad in (
            "      publish: ${{ inputs.publish }}\n",
            "      publish: ${{ false }}\n",
            "      publish: ${{ github.event_name == 'schedule' && false }}\n",
            "      publish: true\n",
            '      publish: "false"\n',
            "      publish: False\n",
            "      publish: false # ${{ x }}\n",
            "",
            line + line.replace("false", "true"),
        ):
            with self.subTest(bad=bad):
                self.assertFalse(publish_is_literal_false(self.text.replace(line, bad)))

    def test_the_call_pins_a_full_sha_equal_to_resolver_revision(self) -> None:
        workflow, _, sha = self.call["uses"].rpartition("@")
        self.assertEqual(RESOLVER_WORKFLOW, workflow)
        self.assertRegex(sha, r"^[0-9a-f]{40}$")
        self.assertEqual(sha, self.call["with"]["resolver_revision"])

    def test_the_call_binds_the_planned_run_and_nothing_else(self) -> None:
        self.assertEqual(
            {
                "repository": "${{ matrix.repository }}",
                "run-id": "${{ matrix.run_id }}",
                "attempt-number": "${{ matrix.attempt }}",
                "resolver_revision": self.call["uses"].rpartition("@")[2],
                "publish": False,
            },
            self.call["with"],
        )

    def test_secrets_are_passed_by_name_never_inherited(self) -> None:
        self.assertEqual(
            {
                "L9_FEEDBACK_TOKEN": "${{ secrets.L9_FEEDBACK_TOKEN }}",
                "L9_FEEDBACK_PSEUDONYM_KEY": "${{ secrets.L9_FEEDBACK_PSEUDONYM_KEY }}",
                "L9_ACQUIRE_TOKEN": "${{ secrets.L9_GITHUB_READ_TOKEN }}",
            },
            self.call["secrets"],
        )

    def test_permissions_are_read_only_and_minimal(self) -> None:
        self.assertEqual({"contents": "read"}, self.workflow["permissions"])
        # The plan lists a private repository's own runs with its token (§113).
        for name in ("plan", "harvest", "record"):
            self.assertEqual(
                {"contents": "read", "actions": "read"}, self.jobs[name]["permissions"]
            )
        self.assertNotRegex(self.text, r"(?m)^\s+[a-z-]+:\s+write\s*$")

    def test_every_job_that_can_carry_a_timeout_has_one(self) -> None:
        self.assertEqual(
            ["plan", "public_targets", "harvest", "record"], list(self.jobs)
        )
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                if "uses" in job:
                    # A job that calls a reusable workflow takes no
                    # timeout-minutes; the called job carries its own.
                    self.assertNotIn("timeout-minutes", job)
                    self.assertNotIn("continue-on-error", job)
                else:
                    self.assertIsInstance(job["timeout-minutes"], int)
                    self.assertLessEqual(job["timeout-minutes"], 15)

    def test_it_runs_on_schedule_dispatch_and_a_self_nights_call_only(self) -> None:
        found = triggers(self.workflow)
        self.assertEqual({"schedule", "workflow_dispatch", "workflow_call"}, set(found))
        (cron,) = found["schedule"]
        minute, hour, *rest = cron["cron"].split()
        self.assertEqual(["*", "*", "*"], rest)
        # Off the hour and half hour, after both nightlies' longest legs.
        self.assertNotIn(int(minute), (0, 30))
        self.assertGreaterEqual(
            int(hour) * 60 + int(minute), 10 * 60 + 13 + 10 + 120 + 30
        )
        self.assertEqual(
            {"repository", "hours"}, set(found["workflow_dispatch"]["inputs"])
        )

    def test_no_workflow_listens_for_it_and_it_listens_for_none(self) -> None:
        name = self.workflow["name"]
        for path in sorted(WORKFLOW.parent.glob("*.y*ml")):
            listened = (
                triggers(yaml.safe_load(path.read_text(encoding="utf-8"))).get(
                    "workflow_run"
                )
                or {}
            )
            with self.subTest(workflow=path.name):
                self.assertNotIn(name, listened.get("workflows", []))
        self.assertNotIn("workflow_run", triggers(self.workflow))

    def test_two_harvests_never_overlap_and_one_leg_never_stops_another(self) -> None:
        self.assertEqual(
            {"group": "pr-failure-harvest", "cancel-in-progress": False},
            self.workflow["concurrency"],
        )
        strategy = self.call["strategy"]
        self.assertIs(False, strategy["fail-fast"])
        self.assertLessEqual(strategy["max-parallel"], 8)
        self.assertEqual(
            "${{ fromJSON(needs.plan.outputs.matrix) }}", strategy["matrix"]
        )

    def test_the_record_job_runs_whatever_the_legs_concluded(self) -> None:
        record = self.jobs["record"]
        self.assertEqual(["plan", "harvest"], record["needs"])
        self.assertEqual(
            "${{ !cancelled() && needs.plan.result == 'success' }}", record["if"]
        )
        self.assertEqual(
            {"retention-days": 30},
            {
                key: value
                for step in record["steps"]
                if "upload-artifact" in step.get("uses", "")
                for key, value in step["with"].items()
                if key == "retention-days"
            },
        )

    def test_the_leg_name_is_the_one_the_record_reads(self) -> None:
        self.assertEqual(harvest.LEG_NAME_EXPRESSION, self.call["name"])
        self.assertEqual(
            harvest.LEG_NAME_EXPRESSION,
            harvest.LEG_NAME.format(
                slug="${{ matrix.slug }}", run_id="${{ matrix.run_id }}"
            ),
        )

    def test_only_the_plan_holds_the_private_read_token_and_nothing_sends(self) -> None:
        for name in ("plan", "record"):
            steps = json.dumps(self.jobs[name]["steps"])
            self.assertNotIn("L9_FEEDBACK", steps)
            self.assertNotRegex(steps, r"curl|https?://")
        self.assertNotIn("L9_GITHUB_READ_TOKEN", json.dumps(self.jobs["record"]))
        self.assertIn("python3 -I tools/pr_failure_harvest.py plan", self.text)

    def test_nightly_remediation_items_does_not_name_it(self) -> None:
        items = yaml.safe_load(
            (WORKFLOW.parent / "nightly-remediation-items.yml").read_text(
                encoding="utf-8"
            )
        )
        self.assertNotIn(
            self.workflow["name"], triggers(items)["workflow_run"]["workflows"]
        )


if __name__ == "__main__":
    unittest.main()

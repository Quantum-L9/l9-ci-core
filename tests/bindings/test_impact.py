"""Topology's change impact beside the engine's verdicts (docs/CONVERGENCE.md, Report)."""

from __future__ import annotations

import io
import json
import pathlib
import sys
import unittest
import zipfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import impact, report  # noqa: E402

META, TOPOLOGY = "Quantum-L9/l9-meta-injector", "Quantum-L9/l9-constellation-topology"
OLD, NEW = "4f82492c5fab79a0c05a4cdac10048ba1a2554cc", "d" * 40


def document(**changes) -> dict:
    """The answer real packets gave when Topology moved and Meta's pin had not."""
    return {
        "schema_version": impact.SCHEMA,
        "after": {"packet_id": "packet:1"},
        "counts_by_timing": {"LATENT": 1},
        "unresolved_impacts": [],
        "repository_changes": [
            {"repository_id": f"repo:{TOPOLOGY}", "after_revision": f"git:{NEW}"}
        ],
        "affected_consumers": [
            {
                "consumer_repository_id": f"repo:{META}",
                "changed_repository_id": f"repo:{TOPOLOGY}",
                "timing": "LATENT",
                "reason": "Meta pins the old commit",
            }
        ],
        "pin_changes": [
            {
                "consumer_repository_id": f"repo:{META}",
                "producer_repository_id": f"repo:{TOPOLOGY}",
                "after_refs": [OLD, "main"],
                "after_revision_status": "DIFFERS_FROM_OBSERVED",
            }
        ],
        **changes,
    }


def moved() -> dict:
    """The next answer, after Meta's pin moved: the producer itself did not change."""
    return document(
        repository_changes=[],
        affected_consumers=[],
        pin_changes=[
            {
                "consumer_repository_id": f"repo:{META}",
                "producer_repository_id": f"repo:{TOPOLOGY}",
                "after_refs": [NEW, "main"],
                "after_revision_status": "MATCHES_OBSERVED",
            }
        ],
    )


def row(
    state: str = "drifted", current: str = OLD, target: str = NEW, **changes
) -> dict:
    return {
        "id": "topology-acceptance",
        "producer": TOPOLOGY,
        "state": state,
        "current": current,
        "target": target,
        **changes,
    }


def held(*documents: dict) -> dict:
    return {
        "source": META,
        "problems": [],
        "units": {
            str(i): {"published_at": "2026-12-25T00:00:00Z", "document": item}
            for i, item in enumerate(documents)
        },
    }


class Runs:
    """A publishing repository's artifacts, as ``gh api`` returns them."""

    def __init__(self) -> None:
        self.artifacts: list[dict] = []
        self.zips: dict[int, bytes] = {}

    def leave(self, unit: str, content: object, day: int, **changes) -> None:
        number = len(self.artifacts) + 1
        run = {"head_branch": "main", "repository_id": 1, "head_repository_id": 1}
        run.update(changes.pop("run", {}))
        self.artifacts.append(
            {
                "id": number,
                "name": f"topology-change-impact-{day}-1-{unit}",
                "expired": False,
                "created_at": f"2026-12-{day:02d}T00:00:00Z",
                "workflow_run": run,
                **changes,
            }
        )
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(impact.DOCUMENT, json.dumps(content))
        self.zips[number] = buffer.getvalue()

    def __call__(self, path: str) -> bytes:
        if path.endswith("/zip"):
            return self.zips[int(path.split("/")[-2])]
        page = int(path.rsplit("=", 1)[1])
        listed = self.artifacts[(page - 1) * 100 : page * 100]
        return json.dumps({"artifacts": listed}).encode()


class CollectTests(unittest.TestCase):
    def test_each_units_newest_document_from_the_default_branch_is_read(self) -> None:
        runs = Runs()
        runs.leave("a", document(counts_by_timing={"LATENT": 9}), 9)
        runs.leave("a", document(), 3)
        runs.leave("a", document(), 12, run={"head_branch": "feature"})
        runs.leave("a", document(), 13, run={"head_repository_id": 2})
        runs.leave("a", document(), 14, expired=True)
        runs.leave("b", document(), 1)
        collected = impact.collect(META, runs)
        self.assertEqual(["a", "b"], sorted(collected["units"]))
        self.assertEqual(
            "2026-12-09T00:00:00Z", collected["units"]["a"]["published_at"]
        )
        self.assertEqual([], collected["problems"])

    def test_a_failed_read_is_a_problem_and_never_an_empty_answer(self) -> None:
        runs = Runs()
        runs.leave("a", {"schema_version": "other"}, 1)
        runs.leave("b", document(), 1)
        collected = impact.collect(META, runs)
        self.assertEqual(["b"], sorted(collected["units"]))
        self.assertIn("a not read", collected["problems"][0])

        def refused(path: str) -> bytes:
            raise impact.ImpactError("HTTP 403")

        self.assertIn(
            "not listed: HTTP 403", impact.collect(META, refused)["problems"][0]
        )


class JudgeTests(unittest.TestCase):
    def judged(self, line: dict, *documents: dict, consumer: str = META) -> str:
        return impact.judge(line, consumer, held(*documents))["judged"]

    def test_both_say_the_pin_is_behind_then_both_say_it_is_current(self) -> None:
        self.assertEqual("agrees", self.judged(row(), document()))
        self.assertEqual("agrees", self.judged(row("converged", current=NEW), moved()))

    def test_a_pin_this_run_moved_agrees_before_and_after_its_merge(self) -> None:
        for state in ("merged", "delivered"):
            self.assertEqual("agrees", self.judged(row(state), document()))
            self.assertEqual("agrees", self.judged(row(state), moved()))
        # Seen at another commit than the one this run moved it to.
        elsewhere = row("merged", target="e" * 40)
        self.assertEqual("other_revision", self.judged(elsewhere, moved()))
        # A proposal that has not merged did not move the pin.
        self.assertEqual("other_revision", self.judged(row("proposed"), moved()))

    def test_a_contradiction_about_the_same_commits_differs(self) -> None:
        self.assertEqual("differs", self.judged(row("converged"), document()))

    def test_a_pin_no_document_covers_is_not_observed(self) -> None:
        self.assertEqual("not_observed", self.judged(row()))
        self.assertEqual(
            "not_observed", self.judged(row(), document(), consumer="Quantum-L9/other")
        )

    def test_a_document_about_another_commit_judges_nothing(self) -> None:
        newer = row(target="e" * 40)
        self.assertEqual("other_revision", self.judged(newer, document()))
        self.assertEqual("other_revision", self.judged(row(), moved()))
        self.assertEqual(
            "other_revision",
            self.judged(row(current=NEW, target="e" * 40), moved()),
        )

    def test_what_either_side_cannot_tell_stays_undetermined(self) -> None:
        unknown = document(pin_changes=[])
        unknown["affected_consumers"][0]["timing"] = "UNDETERMINED"
        self.assertEqual("undetermined", self.judged(row(), unknown))
        self.assertEqual("undetermined", self.judged(row("refused"), document()))
        self.assertEqual("undetermined", self.judged(row(), document(), document()))


class ReportTests(unittest.TestCase):
    def test_the_comparison_is_reported_and_never_gates(self) -> None:
        convergence = {
            "unexplained": [],
            "consumers": {
                META: [row("converged"), row(id="lib", target="1.2.3")],
                "Quantum-L9/other": [row()],
            },
        }
        impact.annotate(convergence, held(document()))
        self.assertEqual(
            {"differs": 1, "not_observed": 1}, convergence["change_impact"]["judged"]
        )
        self.assertNotIn("change_impact", convergence["consumers"][META][1])
        text = "\n".join(impact.lines(convergence))
        self.assertIn("advisory", text)
        self.assertIn(f"DIFFERS {META} topology-acceptance: engine converged", text)
        self.assertFalse(report.failed(convergence))

    def test_a_report_without_it_prints_nothing(self) -> None:
        self.assertEqual([], impact.lines({"consumers": {}}))

    def test_the_report_job_reads_and_never_writes(self) -> None:
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/binding-converge.yml").read_text("utf-8")
        )
        steps = workflow["jobs"]["report"]["steps"]
        mint = next(step["with"] for step in steps if step.get("id") == "app")
        permissions = {k: v for k, v in mint.items() if k.startswith("permission-")}
        self.assertEqual(
            {"permission-contents": "read", "permission-actions": "read"}, permissions
        )


if __name__ == "__main__":
    unittest.main()

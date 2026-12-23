"""The run's convergence report (l9.binding-convergence/v1, AGENTS.md section 86)."""

from __future__ import annotations

import datetime
import json
import pathlib
import shutil
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import converge, report  # noqa: E402

NOW = datetime.datetime(2026, 12, 22, 12, 0, tzinfo=datetime.UTC)
TARGET = "c" * 40


class ReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = pathlib.Path(tempfile.mkdtemp(prefix="l9-report-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.reads: list[str] = []

    def leg(self, consumer: str, verdicts: list[dict]) -> None:
        # One directory per artifact, each holding l9-verdicts.json.
        folder = self.folder / f"l9-binding-verdicts-{consumer.split('/')[1]}"
        folder.mkdir()
        (folder / "l9-verdicts.json").write_text(
            json.dumps({"consumer": consumer, "verdicts": verdicts}), encoding="utf-8"
        )

    def read(self, url: str, token: str):
        self.reads.append(url)
        if "/commits/" in url:
            return 200, {"commit": {"committer": {"date": "2026-12-21T12:00:00Z"}}}
        if "/commits?" in url:
            return 200, [
                {
                    "sha": "1" * 40,
                    "author": {"login": "repo-birth[bot]"},
                    "commit": {"message": "chore(binding): core-self -> x"},
                },
                {
                    "sha": "2" * 40,
                    "author": {"login": "someone"},
                    "commit": {"message": "core-self: advance by hand\n\nbody"},
                },
            ]
        return 404, {}

    def build(self, census: dict | None) -> dict:
        return report.build(census, self.folder, "t", self.read, now=NOW)

    def test_a_report_merges_legs_ages_and_counts(self) -> None:
        self.leg(
            "Quantum-L9/a",
            [
                {
                    "id": "core-l9-release",
                    "class": "core-ref",
                    "producer": "Quantum-L9/l9-ci-core",
                    "state": "drifted",
                    "current": "d" * 40,
                    "target": TARGET,
                    "detail": "x",
                },
                {
                    "id": "lib",
                    "class": "library",
                    "producer": "Quantum-L9/p",
                    "state": "converged",
                    "current": "1.0",
                    "target": "1.0",
                    "detail": "y",
                },
            ],
        )
        self.leg(
            "Quantum-L9/b",
            [
                {
                    "id": "core-ci",
                    "class": "core-ref",
                    "producer": "Quantum-L9/l9-ci-core",
                    "state": "drifted",
                    "current": "d" * 40,
                    "target": TARGET,
                    "detail": "z",
                },
            ],
        )
        census = {
            "summary": {
                "core_references": 3,
                "core_coverage": 1.0,
                "core_unexplained": 0,
                "broken": 0,
                "excepted": 0,
            },
            "references": [],
            "unreadable": ["Quantum-L9/c: GET tree failed with HTTP 502"],
        }
        document = self.build(census)
        self.assertEqual(report.SCHEMA, document["schema"])
        self.assertEqual({"converged": 1, "drifted": 2}, document["outcomes"])
        row = document["consumers"]["Quantum-L9/a"][0]
        self.assertEqual(24.0, row["drift_age_hours"])
        # One read per distinct (producer, target), not per binding.
        self.assertEqual(1, sum(1 for url in self.reads if "/commits/" in url))
        self.assertEqual(
            ["someone"], [m["author"] for m in document["manual_core_advances"]]
        )
        self.assertFalse(report.failed(document))
        text = "\n".join(report.lines(document))
        self.assertIn("manual Core pin advances since", text)
        self.assertIn("target committed 24.0 h ago", text)
        self.assertIn("not read by the census: Quantum-L9/c: GET tree failed", text)

    def test_an_unexplained_core_reference_fails_the_report(self) -> None:
        census = {
            "summary": {
                "core_references": 1,
                "core_coverage": 0.0,
                "core_unexplained": 1,
                "broken": 0,
                "excepted": 0,
            },
            "references": [
                {
                    "repository": "Quantum-L9/x",
                    "file": "f.yml",
                    "line": 3,
                    "surface": ".github/actions/a",
                    "ref": "e" * 40,
                    "class": "unexplained",
                    "reason": "no binding",
                }
            ],
        }
        document = self.build(census)
        self.assertTrue(report.failed(document))
        self.assertIn("UNEXPLAINED", "\n".join(report.lines(document)))

    def test_without_a_census_the_report_says_so_and_does_not_fail(self) -> None:
        document = self.build(None)
        self.assertFalse(document["census_read"])
        self.assertFalse(report.failed(document))
        self.assertIn("NOT READ", "\n".join(report.lines(document)))

    def test_the_cli_writes_the_document(self) -> None:
        out = self.folder / "out.json"
        census = self.folder / "census.json"
        census.write_text(
            json.dumps({"summary": {}, "references": []}), encoding="utf-8"
        )
        original = converge._optional
        converge._optional = lambda url, token: (404, {})  # type: ignore[assignment]
        try:
            code = converge.main(
                [
                    "--token",
                    "t",
                    "report",
                    "--verdicts",
                    str(self.folder),
                    "--census",
                    str(census),
                    "--out",
                    str(out),
                ]
            )
        finally:
            converge._optional = original  # type: ignore[assignment]
        self.assertEqual(0, code)
        self.assertEqual(report.SCHEMA, json.loads(out.read_text())["schema"])


if __name__ == "__main__":
    unittest.main()

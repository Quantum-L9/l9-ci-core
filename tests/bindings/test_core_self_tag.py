"""The v2 tag follows the qualified revision, forward only (AGENTS.md section 86).

A local repository stands in for Core's history; GitHub's refs API is a
mock that records the PATCH. Nothing reaches GitHub.
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import census, converge, model  # noqa: E402

CORE = model.CORE_REPOSITORY
SURFACE = ".github/actions/install-consumer-ci"


def git(cwd: pathlib.Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


class TagTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work = pathlib.Path(tempfile.mkdtemp(prefix="l9-tag-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        git(self.work, "init", "--quiet", "--initial-branch=main")
        self.write(f"{SURFACE}/action.yml", "runs: {using: composite, steps: []}\n")
        self.old = self.commit("old")
        self.write("tools/x.py", "X = 1\n")
        self.target = self.commit("target")
        git(self.work, "switch", "--quiet", "-c", "side", self.old)
        self.write("tools/side.py", "S = 1\n")
        self.side = self.commit("side")
        git(self.work, "switch", "--quiet", "main")
        self.tag = self.old
        self.patches: list[dict] = []

    def write(self, path: str, text: str) -> None:
        target = self.work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", message)
        return git(self.work, "rev-parse", "HEAD")

    def census_of(self, surface: str = SURFACE) -> dict:
        return {
            "references": [
                {
                    "repository": "Quantum-L9/Cognitive.Engine.Graphs",
                    "file": ".github/workflows/ci-quality.yml",
                    "line": 9,
                    "producer": CORE,
                    "surface": surface,
                    "ref": "v2",
                }
            ]
        }

    def advance(self, tag_census: dict | None) -> tuple[bool, str]:
        def optional(url: str, token: str):
            self.assertTrue(url.endswith("/git/ref/tags/v2"), url)
            return 200, {"object": {"sha": self.tag, "type": "commit"}}

        def request(method: str, url: str, token: str, body=None):
            self.assertEqual("PATCH", method)
            self.assertTrue(url.endswith(f"/repos/{CORE}/git/refs/tags/v2"), url)
            self.patches.append(body)
            return 200, {}

        def resolve(history: census.CoreHistory, ref: str) -> str | None:
            self.assertRegex(ref, "^[0-9a-f]{40}$", "only origin knows a tag's commit")
            return ref

        with (
            mock.patch.object(converge, "_optional", side_effect=optional),
            mock.patch.object(converge, "_request", side_effect=request),
            mock.patch.object(census.CoreHistory, "resolve", resolve),
        ):
            return converge._advance_tag(self.work, "token", self.target, tag_census)

    def test_a_failed_request_blocks_the_verdict_and_ends_nothing(self) -> None:
        lost = converge.writer.ApplyError("PATCH refs failed: RemoteDisconnected()")
        merged = converge.Verdict(
            mock.Mock(), converge.MERGED, "#7 merged", target=self.target
        )
        for request in ("_optional", "_request"):
            answers = {
                "_optional": mock.Mock(
                    return_value=(200, {"object": {"sha": self.old}})
                ),
                "_request": mock.Mock(return_value=(200, {})),
                request: mock.Mock(side_effect=lost),
            }
            with self.subTest(request), mock.patch.multiple(converge, **answers):
                verdict = converge._with_tag(
                    self.work, "token", merged, self.census_of()
                )
            self.assertEqual(converge.BLOCKED, verdict.state)
            self.assertEqual(
                "moving v2 failed: PATCH refs failed: RemoteDisconnected(); #7 merged",
                verdict.detail,
            )

    def test_only_cores_own_pins_in_its_own_leg_move_the_tag(self) -> None:
        for consumer, klass, state, said in (
            (CORE, model.CORE_SELF, converge.CONVERGED, "pins current; v2 moved"),
            (CORE, model.CORE_SELF, converge.MERGED, "pins current; v2 moved"),
            (CORE, model.CORE_SELF, converge.PROPOSED, "pins current"),
            (CORE, model.WORKFLOW_ENV, converge.CONVERGED, "pins current"),
            ("Quantum-L9/consumer", model.CORE_SELF, converge.CONVERGED,
             "pins current"),
        ):  # fmt: skip
            binding = mock.Mock(klass=klass)
            pins = converge.Verdict(binding, state, "pins current", target=self.target)
            with (
                self.subTest(consumer=consumer, klass=klass, state=state),
                mock.patch.object(converge, "evaluate", return_value=pins),
                mock.patch.object(
                    converge, "_advance_tag", return_value=(True, "v2 moved")
                ),
            ):
                [verdict] = converge.converge(
                    mock.Mock(consumer=consumer, bindings=[binding]),
                    self.work,
                    "token",
                    dry_run=False,
                )
                self.assertEqual((state, said), (verdict.state, verdict.detail))

    def test_a_forward_move_is_one_unforced_patch(self) -> None:
        moved, said = self.advance(self.census_of())
        self.assertTrue(moved, said)
        self.assertEqual([{"sha": self.target, "force": False}], self.patches)
        self.assertIn(f"{self.old[:12]} -> {self.target[:12]}", said)

    def test_a_tag_already_there_makes_no_call(self) -> None:
        self.tag = self.target
        moved, said = self.advance(self.census_of())
        self.assertFalse(moved)
        self.assertEqual([], self.patches)
        self.assertIn("already names", said)

    def test_without_a_census_the_tag_stays(self) -> None:
        moved, said = self.advance(None)
        self.assertFalse(moved)
        self.assertEqual([], self.patches)
        self.assertIn("no census", said)

    def test_a_census_that_missed_a_repository_is_not_one(self) -> None:
        # What it could not read may call a surface that the move would remove.
        missed = {**self.census_of(), "unreadable": ["Quantum-L9/x: no answer"]}
        moved, said = self.advance(missed)
        self.assertFalse(moved)
        self.assertEqual([], self.patches)
        self.assertIn("could not read 1 repositories", said)
        self.assertIn("(Quantum-L9/x: no answer)", said)

    def test_a_tag_off_the_target_line_is_never_moved(self) -> None:
        self.tag = self.side
        moved, said = self.advance(self.census_of())
        self.assertFalse(moved)
        self.assertEqual([], self.patches)
        self.assertIn("only moves forward", said)

    def test_a_move_that_would_break_a_v2_user_is_refused(self) -> None:
        git(self.work, "rm", "--quiet", "-r", SURFACE)
        self.target = self.commit("remove the action")
        moved, said = self.advance(self.census_of())
        self.assertFalse(moved)
        self.assertEqual([], self.patches)
        self.assertIn("would break 1 reference", said)

    def test_a_v2_user_already_broken_does_not_hold_the_tag(self) -> None:
        moved, said = self.advance(self.census_of(".github/actions/gone"))
        self.assertTrue(moved, said)


class ContractTests(unittest.TestCase):
    """The engine is the one REST writer of a tag ref; the script stays, unwired."""

    def test_the_release_plane_names_the_engine_as_routine_writer(self) -> None:
        import yaml

        plane = yaml.safe_load((ROOT / ".l9/release-plane.yaml").read_text())
        v2 = plane["release_writers"]["namespaces"]["transitional_consumer_installer"]
        self.assertEqual("tools/l9_bindings/converge.py", v2["routine_writer"])
        self.assertEqual("tools/publish_consumer_ci_tag.sh", v2["authorized_writer"])
        self.assertTrue((ROOT / v2["authorized_writer"]).is_file())

    def test_no_other_surface_writes_a_tag_ref_over_rest(self) -> None:
        writes = re.compile(r"git/refs/tags/")
        found = sorted(
            str(path.relative_to(ROOT))
            for folder in ("tools", ".github")
            for path in (ROOT / folder).rglob("*")
            if path.is_file()
            and path.suffix in {".py", ".sh", ".yml", ".yaml"}
            and writes.search(path.read_text(encoding="utf-8", errors="replace"))
        )
        self.assertEqual(["tools/l9_bindings/converge.py"], found)


if __name__ == "__main__":
    unittest.main()


class CensusReadTests(unittest.TestCase):
    def test_only_a_census_document_is_read(self) -> None:
        folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        path = folder / "c.json"
        path.write_text(
            '{"schema": "l9.binding-census/failed", "exit": 2}', encoding="utf-8"
        )
        self.assertIsNone(converge._read_census(path))
        path.write_text(
            '{"schema": "l9.binding-census/v1", "references": []}', encoding="utf-8"
        )
        self.assertEqual("l9.binding-census/v1", converge._read_census(path)["schema"])
        self.assertIsNone(converge._read_census(folder / "absent.json"))


class ConfinedPathTests(unittest.TestCase):
    """CLI-named files stay under the working or temp directories (Sonar S8707)."""

    def test_a_temp_path_is_accepted(self) -> None:
        folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        self.assertEqual(
            pathlib.Path(os.path.realpath(folder / "x.json")),
            converge._confined(folder / "x.json"),
        )

    def test_an_escaping_path_is_refused(self) -> None:
        for path in ("/etc/passwd", "../../../../etc/shadow"):
            with self.subTest(path=path):
                with self.assertRaises(converge.PathRefused):
                    converge._confined(pathlib.Path(path))

    def test_a_refused_census_is_no_census(self) -> None:
        self.assertIsNone(converge._read_census(pathlib.Path("/etc/passwd")))

    def test_the_report_stage_refuses_an_escaping_out(self) -> None:
        folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        code = converge.main(
            [
                "--token",
                "t",
                "report",
                "--verdicts",
                str(folder),
                "--out",
                "/etc/l9-report.json",
            ]
        )
        self.assertEqual(2, code)

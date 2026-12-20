"""CI-SELECTIVE-REUSE L1: would the shadow scope have run every failed test?"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import unittest
import unittest.mock
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "scope_shadow_mismatch.py"


def _load_tool() -> Any:
    spec = importlib.util.spec_from_file_location("l9_scope_shadow_mismatch", TOOL)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tool = _load_tool()

REPOSITORY = "Quantum-L9/example"
SELECTED = ["tests/test_a.py", "tests/guards/test_guard.py"]


def shadow(would: str = "scoped", paths: list[str] | None = None) -> dict[str, Any]:
    return {
        "action": "full",
        "shadow": {
            "causes": ["make_paths"],
            "would": would,
            "would_select": len(SELECTED if paths is None else paths),
            "would_paths": SELECTED if paths is None else paths,
        },
    }


def session(failed=(), errored=(), **extra: Any) -> dict[str, Any]:
    line = {
        "schema": "l9.analyze-pytest-session/v2",
        "role": "session",
        "collection_errors": 0,
        "outcomes": {
            "failed": list(failed),
            "errored": list(errored),
            "skipped": [],
            "unreported": [],
        },
    }
    line.update(extra)
    return line


def archive(scope: Any, sessions: list[dict] | None, name: str = "test-fast") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as target:
        if scope is not None:
            target.writestr("l9-analyze-report/test-scope.json", json.dumps(scope))
        if sessions is not None:
            target.writestr(
                f"l9-analyze-report/pytest-sessions-{name}.jsonl",
                "".join(json.dumps(line) + "\n" for line in sessions),
            )
    return buffer.getvalue()


class JudgeTests(unittest.TestCase):
    def test_every_failure_inside_the_would_be_scope_is_clean(self) -> None:
        verdict = tool.judge(shadow(), [session(failed=["tests/test_a.py::test_x"])])
        self.assertEqual("clean", verdict["verdict"])
        self.assertEqual(1, verdict["failed_files"])

    def test_a_passing_run_is_clean(self) -> None:
        self.assertEqual(
            "clean", tool.judge(shadow("none", []), [session()])["verdict"]
        )

    def test_a_failure_outside_the_would_be_scope_is_a_candidate(self) -> None:
        verdict = tool.judge(
            shadow(),
            [
                session(
                    failed=["tests/test_a.py::test_x"],
                    errored=["tests/test_other.py::Case::test_y"],
                )
            ],
        )
        self.assertEqual("candidate", verdict["verdict"])
        self.assertEqual(["tests/test_other.py"], verdict["outside"])

    def test_a_session_rooted_below_the_workspace_still_matches(self) -> None:
        verdict = tool.judge(
            shadow(), [session(failed=["guards/test_guard.py::test_g"])]
        )
        self.assertEqual("clean", verdict["verdict"])

    def test_a_same_named_file_elsewhere_is_not_the_selected_one(self) -> None:
        verdict = tool.judge(shadow(), [session(failed=["other/test_a.py::test_x"])])
        self.assertEqual("candidate", verdict["verdict"])

    def test_no_record_or_a_whole_suite_record_is_not_applicable(self) -> None:
        for scope in (None, {}, {"shadow": None}, shadow("full"), {"shadow": "x"}):
            with self.subTest(scope=scope):
                self.assertEqual(
                    {"verdict": "not_applicable"}, tool.judge(scope, [session()])
                )

    def test_unreadable_outcomes_are_unknown_never_clean(self) -> None:
        cases = {
            "no sessions": None,
            "no controller": [{"role": "worker"}],
            "written before outcomes": [
                {"schema": "l9.analyze-pytest-session/v2", "role": "session"}
            ],
            "collection errors": [session(collection_errors=1)],
            "a list is missing": [
                {"role": "session", "outcomes": {"failed": [], "errored": None}}
            ],
        }
        for name, sessions in cases.items():
            with self.subTest(case=name):
                verdict = tool.judge(shadow(), sessions)
                self.assertEqual("unknown", verdict["verdict"])
                self.assertTrue(verdict["reason"])

    def test_a_record_without_its_paths_is_unknown(self) -> None:
        scope = shadow()
        del scope["shadow"]["would_paths"]
        self.assertEqual("unknown", tool.judge(scope, [session()])["verdict"])


class ArchiveTests(unittest.TestCase):
    def test_the_scope_and_the_test_phase_sessions_are_read(self) -> None:
        for phase in ("test", "test-fast"):
            with self.subTest(phase=phase):
                scope, sessions = tool.read_archive(
                    archive(shadow(), [session(), session()], phase)
                )
                self.assertEqual("scoped", scope["shadow"]["would"])
                self.assertEqual(2, len(sessions))

    def test_another_phase_s_sessions_are_not_the_test_phase(self) -> None:
        scope, sessions = tool.read_archive(archive(shadow(), [session()], "validate"))
        self.assertIsNotNone(scope)
        self.assertIsNone(sessions)

    def test_a_broken_archive_or_member_reads_as_missing(self) -> None:
        self.assertEqual((None, None), tool.read_archive(b"not a zip"))
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as target:
            target.writestr("test-scope.json", "{not json")
            target.writestr("pytest-sessions-test.jsonl", "{not json\n")
        self.assertEqual((None, None), tool.read_archive(buffer.getvalue()))

    def test_an_oversized_archive_is_not_opened(self) -> None:
        self.assertEqual(
            (None, None), tool.read_archive(b"0" * (tool.MAX_ARCHIVE_BYTES + 1))
        )


class CollectTests(unittest.TestCase):
    def transport(self, archives: dict[int, bytes], names: dict[int, str]):
        listing = {
            "artifacts": [
                {
                    "id": number,
                    "name": name,
                    "expired": False,
                    "workflow_run": {"id": 900 + number, "head_sha": f"sha{number}"},
                }
                for number, name in names.items()
            ]
        }

        def get(path: str) -> bytes:
            if path.endswith("/zip"):
                number = int(path.split("/")[-2])
                if number not in archives:
                    raise tool.MismatchError("gone")
                return archives[number]
            return json.dumps(listing).encode()

        return get

    def test_runs_are_tallied_and_only_judged_runs_are_listed(self) -> None:
        receipt = tool.RECEIPT_PREFIX
        names = {
            1: receipt + "1-1-org",
            2: receipt + "2-1-org",
            3: receipt + "3-1-org",
            4: "l9-core-scanners-4",
            5: receipt + "5-1-org",
        }
        archives = {
            1: archive(shadow(), [session()]),
            2: archive(shadow(), [session(failed=["tests/test_z.py::test_z"])]),
            3: archive({"action": "scoped"}, [session()]),
        }
        result = tool.collect(self.transport(archives, names), REPOSITORY, 10)
        self.assertEqual(4, result["artifacts"])
        self.assertEqual(
            {"candidate": 1, "clean": 1, "unknown": 1, "not_applicable": 1},
            result["verdicts"],
        )
        self.assertEqual(
            ["clean", "candidate", "unknown"],
            [run["verdict"] for run in result["runs"]],
        )
        self.assertEqual(902, result["runs"][1]["run_id"])
        self.assertEqual(["tests/test_z.py"], result["runs"][1]["outside"])

    def test_the_limit_bounds_the_artifacts_read(self) -> None:
        names = {number: f"{tool.RECEIPT_PREFIX}{number}" for number in range(1, 6)}
        archives = {number: archive(shadow(), [session()]) for number in names}
        result = tool.collect(self.transport(archives, names), REPOSITORY, 2)
        self.assertEqual(2, result["artifacts"])

    def test_an_unreadable_listing_is_an_error(self) -> None:
        with self.assertRaises(tool.MismatchError):
            tool.receipt_artifacts(lambda _: b"{}", REPOSITORY, 5)


class MainTests(unittest.TestCase):
    def test_main_writes_the_report_to_standard_output(self) -> None:
        names = {1: tool.RECEIPT_PREFIX + "1-1-org"}
        archives = {1: archive(shadow(), [session()])}
        listing = {
            "artifacts": [
                {"id": 1, "name": names[1], "expired": False, "workflow_run": {}}
            ]
        }

        def get(path: str) -> bytes:
            return (
                archives[1] if path.endswith("/zip") else json.dumps(listing).encode()
            )

        printed = io.StringIO()
        with (
            unittest.mock.patch.object(tool, "gh_transport", lambda: get),
            unittest.mock.patch("sys.stdout", printed),
        ):
            self.assertEqual(0, tool.main(["--gh", "--repository", REPOSITORY]))
        report = json.loads(printed.getvalue())
        self.assertEqual(tool.SCHEMA, report["schema"])
        self.assertEqual({"candidate": 0, "clean": 1, "unknown": 0, "not_applicable": 0},
                         report["repositories"][0]["verdicts"])  # fmt: skip

    def test_main_without_a_token_or_gh_refuses(self) -> None:
        with (
            unittest.mock.patch.dict("os.environ", {"L9_REPORT_READ_TOKEN": ""}),
            unittest.mock.patch("sys.stderr", io.StringIO()),
        ):
            self.assertEqual(2, tool.main(["--repository", REPOSITORY]))

    def test_main_reports_an_unreadable_listing(self) -> None:
        with (
            unittest.mock.patch.object(tool, "gh_transport", lambda: lambda _: b"{}"),
            unittest.mock.patch("sys.stderr", io.StringIO()) as errors,
        ):
            self.assertEqual(1, tool.main(["--gh", "--repository", REPOSITORY]))
        self.assertIn("unreadable", errors.getvalue())

    def test_gh_transport_returns_bytes_and_raises_on_failure(self) -> None:
        done = unittest.mock.Mock(returncode=0, stdout=b"{}", stderr=b"")
        failed = unittest.mock.Mock(returncode=1, stdout=b"", stderr=b"HTTP 404\n")
        with unittest.mock.patch.object(tool.subprocess, "run", return_value=done):
            self.assertEqual(b"{}", tool.gh_transport()("/x"))
        with (
            unittest.mock.patch.object(tool.subprocess, "run", return_value=failed),
            self.assertRaises(tool.MismatchError) as raised,
        ):
            tool.gh_transport()("/x")
        self.assertIn("HTTP 404", str(raised.exception))

    def test_token_transport_sends_the_token_and_wraps_errors(self) -> None:
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"data"
        with unittest.mock.patch.object(
            tool.urllib.request, "urlopen", return_value=response
        ) as opened:
            self.assertEqual(b"data", tool.token_transport("t0ken")("/x"))
        request = opened.call_args[0][0]
        self.assertEqual("Bearer t0ken", request.get_header("Authorization"))
        with (
            unittest.mock.patch.object(
                tool.urllib.request,
                "urlopen",
                side_effect=tool.urllib.error.URLError("x"),
            ),
            self.assertRaises(tool.MismatchError),
        ):
            tool.token_transport("t0ken")("/x")


if __name__ == "__main__":
    unittest.main()

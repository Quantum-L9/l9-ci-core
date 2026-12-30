"""A public repository runs public targets only (AGENTS.md section 111).

Core is public, so a leg's job name, log, summary and artifacts are public. A
target runs here only when GitHub's live answer proves it public; anything else
is left out and counted, never named. The three layers are tested in turn: the
planners' selection, the first step of every leg (executed against a local
server), and the reading back of a run's job and artifact names. The last class
holds every workflow to them.
"""

from __future__ import annotations

import contextlib
import functools
import http.server
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import nightly_sink  # noqa: E402
import promotion_canary  # noqa: E402
import target_visibility as tv  # noqa: E402

WORKFLOWS = ROOT / ".github" / "workflows"
HOST = "example/host"
OPEN = "example/open-repo"
CLOSED = "example/private-repo"


def body(repository: str, private: bool) -> dict[str, Any]:
    return {
        "full_name": repository,
        "private": private,
        "visibility": "private" if private else "public",
    }


def reader(
    answers: Mapping[str, tuple[int, object]] | None = None,
    *,
    host: str = HOST,
    host_private: bool = False,
    default: Callable[[str], tuple[int, object]] | None = None,
) -> tv.Read:
    """A stand-in for GitHub: every repository is public unless told otherwise."""
    known = {name.lower(): answer for name, answer in (answers or {}).items()}

    def read(repository: str) -> tuple[int, object]:
        if repository.lower() == host.lower():
            return 200, body(host, host_private)
        if repository.lower() in known:
            return known[repository.lower()]
        return default(repository) if default else (200, body(repository, False))

    return read


@contextlib.contextmanager
def github(host: str = HOST, **options: Any) -> Iterator[None]:
    """Run a planner as ``host``, with :func:`reader` in place of api.github.com."""
    read = reader(host=host, **options)
    with (
        mock.patch.object(tv, "github_read", lambda token: read),
        mock.patch.dict("os.environ", {tv.HOST_ENV: host}),
    ):
        yield


def entry(repository: str, private: bool = False, **more: Any) -> dict[str, Any]:
    return {"repository": repository, "branch": "main", "private": private, **more}


#: Every live answer that is not proof of a public repository.
NOT_PUBLIC: dict[str, tuple[int, object]] = {
    "private": (200, body(CLOSED, True)),
    "not found": (404, {"message": "Not Found"}),
    "forbidden": (403, None),
    "rate limited": (429, None),
    "moved": (301, None),
    "server error": (500, None),
    "network failure": (0, None),
    "not an object": (200, ["x"]),
    "no body": (200, None),
    "no private field": (200, {"full_name": CLOSED, "visibility": "public"}),
    "null private field": (200, {**body(CLOSED, False), "private": None}),
    "internal": (200, {**body(CLOSED, False), "visibility": "internal"}),
    "another repository": (200, body("example/renamed", False)),
}


class SelectTests(unittest.TestCase):
    def test_a_public_target_is_kept(self) -> None:
        chosen = tv.select([entry(OPEN)], tv.Visibility(HOST, reader()))
        self.assertEqual([OPEN], [e["repository"] for e in chosen.kept])
        self.assertEqual((0, 0), (chosen.omitted, chosen.unproven))

    def test_anything_but_proof_of_public_is_left_out(self) -> None:
        for name, answer in NOT_PUBLIC.items():
            with self.subTest(answer=name):
                chosen = tv.select(
                    [entry(CLOSED), entry(OPEN)],
                    tv.Visibility(HOST, reader({CLOSED: answer})),
                )
                self.assertEqual([OPEN], [e["repository"] for e in chosen.kept])
                self.assertEqual((1, 1), (chosen.omitted, chosen.unproven))

    def test_a_target_declared_private_is_left_out_whatever_github_says(self) -> None:
        chosen = tv.select(
            [entry(CLOSED, True)],
            tv.Visibility(HOST, reader({CLOSED: (200, body(CLOSED, False))})),
        )
        self.assertEqual([], chosen.kept)
        # Expected to be left out, so it is counted and fails nothing.
        self.assertEqual((1, 0), (chosen.omitted, chosen.unproven))

    def test_a_private_host_keeps_everything_and_reads_no_target(self) -> None:
        read: list[str] = []
        host = reader(host_private=True)

        def spy(repository: str) -> tuple[int, object]:
            read.append(repository)
            return host(repository)

        entries = [entry(CLOSED, True), entry(OPEN), entry("example/unread")]
        chosen = tv.select(entries, tv.Visibility(HOST, spy))
        self.assertEqual(entries, chosen.kept)
        self.assertEqual((0, 0), (chosen.omitted, chosen.unproven))
        self.assertEqual([HOST], read)

    def test_a_host_that_cannot_be_read_counts_as_public(self) -> None:
        for status in (0, 403, 404, 500):
            with self.subTest(status=status):
                visibility = tv.Visibility(
                    HOST, lambda _, status=status: (status, None)
                )
                self.assertFalse(visibility.host_private())
                self.assertEqual(
                    1, tv.select([entry(CLOSED, True)], visibility).omitted
                )
        self.assertFalse(tv.Visibility("", reader()).host_private())

    def test_what_it_says_names_no_repository(self) -> None:
        chosen = tv.select(
            [entry(CLOSED), entry("example/other", True)],
            tv.Visibility(HOST, reader({CLOSED: (404, None)})),
        )
        for text in (chosen.notice(), chosen.problem()):
            self.assertNotIn("private-repo", text)
            self.assertNotIn("example/other", text)
        self.assertTrue(chosen.notice().startswith("2 "))
        self.assertTrue(chosen.problem().startswith("1 "))

    def test_each_repository_is_read_once_and_a_bad_name_never(self) -> None:
        read: list[str] = []
        answer = reader()

        def spy(repository: str) -> tuple[int, object]:
            read.append(repository)
            return answer(repository)

        visibility = tv.Visibility(HOST, spy)
        for name in (OPEN, OPEN.upper(), "a/../b", "noslash", "a/b/c", ""):
            visibility.public(name)
        self.assertEqual([OPEN], read)

    def test_only_a_network_failure_or_a_server_error_is_read_again(self) -> None:
        for status, tries in ((0, 3), (502, 3), (404, 1), (403, 1), (200, 1)):
            calls: list[str] = []

            def transport(
                token: str, prefix: str, calls: list[str] = calls, status: int = status
            ) -> Any:
                self.assertEqual("t", token)

                def call(method: str, path: str, sent: object) -> tuple[int, object]:
                    self.assertEqual(("GET", prefix, None), (method, path, sent))
                    calls.append(path)
                    return status, None

                return call

            with (
                self.subTest(status=status),
                mock.patch.object(tv.nightly_apply, "http_transport", transport),
                mock.patch.object(tv.time, "sleep"),
            ):
                self.assertEqual((status, None), tv.github_read("t")(OPEN))
                self.assertEqual([f"/repos/{OPEN}"] * tries, calls)


class PlannerTests(unittest.TestCase):
    """The nightly and canary planners print and plan only proven public targets."""

    KEPT = "Quantum-L9/open-repo"
    LEFT_OUT = "Quantum-L9/private-repo"

    def plan(
        self, entries: list[dict[str, Any]], **options: Any
    ) -> tuple[dict[str, str], str]:
        """(outputs, everything printed) of ``nightly_sink.py plan``."""
        pc = nightly_sink._canary()
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / pc.DECLARATION
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"schema": pc.SCHEMA, "repositories": entries}))
            output = Path(tmp) / "out"
            with (
                github(**options),
                mock.patch.dict("os.environ", {"GITHUB_OUTPUT": str(output)}),
                mock.patch.object(nightly_sink, "ROOT", Path(tmp)),
                mock.patch.object(pc, "ls_remote", return_value="a" * 40),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(out),
            ):
                self.assertEqual(0, nightly_sink.main(["plan"]))
            outputs = dict(
                line.split("=", 1) for line in output.read_text().splitlines()
            )
        return outputs, out.getvalue() + json.dumps(outputs)

    def legs(self, outputs: dict[str, str]) -> list[str]:
        matrix = json.loads(outputs["matrix"] or '{"include": []}')
        return [leg["repository"] for leg in matrix["include"]]

    def test_a_target_declared_private_is_omitted_and_not_named(self) -> None:
        outputs, printed = self.plan([entry(self.KEPT), entry(self.LEFT_OUT, True)])
        self.assertEqual([self.KEPT], self.legs(outputs))
        self.assertEqual("", outputs["unresolved"])
        self.assertNotIn("private-repo", printed)
        self.assertIn("1 declared target(s) left out", printed)

    def test_an_unreadable_target_is_omitted_fails_the_run_and_is_not_named(
        self,
    ) -> None:
        for name, answer in NOT_PUBLIC.items():
            with self.subTest(answer=name):
                outputs, printed = self.plan(
                    [entry(self.KEPT), entry(self.LEFT_OUT)],
                    answers={self.LEFT_OUT: answer},
                )
                self.assertEqual([self.KEPT], self.legs(outputs))
                # The workflow's `unresolved` job fails the run on this.
                [miss] = json.loads(outputs["unresolved"])
                self.assertEqual(nightly_sink.NOT_NAMED, miss["repository"])
                self.assertNotIn("private-repo", printed)

    def test_a_private_host_plans_every_target(self) -> None:
        outputs, _ = self.plan(
            [entry(self.KEPT), entry(self.LEFT_OUT, True)], host_private=True
        )
        self.assertEqual([self.KEPT, self.LEFT_OUT], self.legs(outputs))
        self.assertEqual("", outputs["unresolved"])

    def own(self, *, host_private: bool = True, **env: str) -> tuple[int, str, str]:
        """(exit code, outputs, printed) of the plan of a repository's own night
        (AGENTS.md §113). No declaration exists there, so none can be read."""
        read = reader(host=HOST, host_private=host_private)

        def answered(repository: str) -> tuple[int, object]:
            status, answer = read(repository)
            assert isinstance(answer, dict)
            return status, {**answer, "default_branch": "trunk"}

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            output.touch()
            values = {
                tv.HOST_ENV: HOST,
                tv.SELF_ENV: "true",
                "GITHUB_SHA": "b" * 40,
                "GITHUB_REF": "refs/heads/trunk",
                "GITHUB_OUTPUT": str(output),
                **env,
            }
            with (
                mock.patch.object(tv, "github_read", lambda token: answered),
                mock.patch.dict("os.environ", values),
                mock.patch.object(nightly_sink, "ROOT", Path(tmp)),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(out),
            ):
                code = nightly_sink.main(["plan"])
            return code, output.read_text(), out.getvalue()

    def test_a_repositorys_own_night_plans_itself_at_the_runs_commit(self) -> None:
        for host_private in (True, False):
            with self.subTest(host_private=host_private):
                code, outputs, _ = self.own(host_private=host_private)
                self.assertEqual(0, code)
                values = dict(line.split("=", 1) for line in outputs.splitlines())
                self.assertEqual("", values["unresolved"])
                self.assertEqual(
                    [
                        {
                            "repository": HOST,
                            "branch": "trunk",
                            # Read with the job's own token, whatever it is.
                            "private": False,
                            "revision": "b" * 40,
                            "slug": "example-host",
                            "name": "host",
                        }
                    ],
                    json.loads(values["matrix"])["include"],
                )

    def test_an_own_night_off_the_default_branch_or_unreadable_is_refused(self) -> None:
        for env, reason in (
            ({"GITHUB_REF": "refs/heads/other"}, "default branch, trunk, only"),
            ({"GITHUB_REF": "refs/pull/1/merge"}, "default branch, trunk, only"),
            ({"GITHUB_SHA": ""}, "names no repository and commit"),
        ):
            with self.subTest(env=env):
                code, outputs, printed = self.own(**env)
                self.assertEqual((2, ""), (code, outputs))
                self.assertIn(reason, printed)
        with (
            mock.patch.object(
                tv, "github_read", lambda token: lambda name: (404, None)
            ),
            self.assertRaisesRegex(tv.VisibilityError, "grant contents: read"),
        ):
            tv.own_target(
                {tv.HOST_ENV: HOST, tv.SELF_ENV: "true", "GITHUB_SHA": "b" * 40}
            )

    def test_cores_own_run_has_no_own_target(self) -> None:
        for value in ("", "false"):
            self.assertIsNone(tv.own_target({tv.HOST_ENV: HOST, tv.SELF_ENV: value}))

    def test_a_refused_dispatch_does_not_repeat_the_name_it_was_given(self) -> None:
        for repository in (self.LEFT_OUT, "Quantum-L9/unscanned-repo"):
            out = io.StringIO()
            with (
                self.subTest(repository=repository),
                tempfile.TemporaryDirectory() as tmp,
            ):
                pc = nightly_sink._canary()
                path = Path(tmp) / pc.DECLARATION
                path.parent.mkdir(parents=True)
                declared = [
                    entry(self.KEPT),
                    entry("Quantum-L9/unscanned-repo", nightly=False),
                ]
                path.write_text(
                    json.dumps({"schema": pc.SCHEMA, "repositories": declared})
                )
                with (
                    github(),
                    mock.patch.object(nightly_sink, "ROOT", Path(tmp)),
                    mock.patch.dict(
                        "os.environ", {"L9_NIGHTLY_REPOSITORY": repository}
                    ),
                    contextlib.redirect_stdout(out),
                    contextlib.redirect_stderr(out),
                ):
                    self.assertEqual(2, nightly_sink.main(["plan"]))
                self.assertNotIn(repository.split("/")[1], out.getvalue())

    def test_the_shipped_declaration_declares_no_private_repository(self) -> None:
        # The file is public, so an entry in it publishes a name.
        entries = promotion_canary.load_declaration(ROOT)
        self.assertEqual([], [e["repository"] for e in entries if e["private"]])


# --- the leg's first step ---------------------------------------------------------


class _Api:
    """api.github.com on a local port, answering from a table; records each read."""

    def __init__(self, answers: Mapping[str, list[tuple[int, object]]]) -> None:
        self.reads: list[tuple[str, str]] = []
        waiting = {name: list(replies) for name, replies in answers.items()}
        api = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - http.server's name
                name = self.path.removeprefix("/repos/")
                api.reads.append((name, self.headers.get("Authorization", "")))
                replies = waiting.get(name) or [(404, {"message": "Not Found"})]
                status, answer = replies.pop(0) if len(replies) > 1 else replies[0]
                data = (
                    answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                )
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: object) -> None:
                del args

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self) -> _Api:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self.server.shutdown()
        self.server.server_close()


class LegStepTests(unittest.TestCase):
    def leg(
        self,
        target: list[tuple[int, object]],
        *,
        host: tuple[int, object] = (200, body(HOST, False)),
        declared: str = "false",
    ) -> tuple[int, str, list[tuple[str, str]]]:
        [step] = yaml.safe_load("steps:\n" + tv.LEG_STEP)["steps"]
        with _Api({HOST: [host], CLOSED: target}) as api:
            completed = subprocess.run(
                ["bash", "-c", step["run"]],
                env={
                    "PATH": os.environ["PATH"],
                    "GITHUB_API_URL": api.url,
                    "HOST": HOST,
                    "TARGET": CLOSED,
                    "DECLARED_PRIVATE": declared,
                    "READ_TOKEN": "job-token",
                },
                capture_output=True,
                text=True,
                check=False,
            )
            return completed.returncode, completed.stdout + completed.stderr, api.reads

    def test_a_target_proven_public_runs(self) -> None:
        code, output, reads = self.leg([(200, body(CLOSED, False))])
        self.assertEqual(0, code, output)
        self.assertEqual(
            [(HOST, "Bearer job-token"), (CLOSED, "Bearer job-token")], reads
        )

    def test_anything_else_is_refused_without_its_name(self) -> None:
        answers = {
            name: answer
            for name, answer in NOT_PUBLIC.items()
            # Tried again with a pause; the next test covers one.
            if answer[0] not in (0, 301, 500)
        }
        for name, answer in answers.items():
            with self.subTest(answer=name):
                code, output, _ = self.leg([answer])
                self.assertEqual(1, code, output)
                self.assertIn("::error title=Target visibility::", output)
                self.assertNotIn("private-repo", output)

    def test_a_server_error_is_tried_again_and_a_lasting_one_refuses(self) -> None:
        code, output, reads = self.leg([(502, None), (200, body(CLOSED, False))])
        self.assertEqual(0, code, output)
        self.assertEqual(3, len(reads))
        code, output, reads = self.leg([(200, b"not json")])
        self.assertEqual(1, code, output)
        self.assertEqual(4, len(reads))

    def test_a_target_declared_private_is_refused_though_github_says_public(
        self,
    ) -> None:
        for declared in ("true", ""):
            with self.subTest(declared=declared):
                code, output, _ = self.leg(
                    [(200, body(CLOSED, False))], declared=declared
                )
                self.assertEqual(1, code, output)

    def test_a_private_host_runs_a_private_target(self) -> None:
        code, output, reads = self.leg(
            [(404, None)], host=(200, body(HOST, True)), declared="true"
        )
        self.assertEqual(0, code, output)
        self.assertEqual([HOST], [name for name, _ in reads])

    def test_an_unreadable_host_counts_as_public(self) -> None:
        code, output, _ = self.leg([(404, None)], host=(404, None), declared="true")
        self.assertEqual(1, code, output)


class GateTests(unittest.TestCase):
    def test_every_status_function_waits_for_the_first_step(self) -> None:
        steps = (
            "        if: always()\n"
            "        if: always() && steps.x.outcome == 'success'\n"
            "        if: ${{ !cancelled() }}\n"
            "        if: ${{ !cancelled() && (steps.x.outputs.y == 'true') }}\n"
            "        if: >-\n"
            "          !cancelled() &&\n"
            "          steps.x.outputs.y == 'true'\n"
            "        if: steps.x.outputs.y == 'true'\n"
            "    if: ${{ always() }}\n"
            "      # with `if: always()`\n"
        )
        gated = tv.gate(steps)
        self.assertEqual(
            "        if: always() && steps.target_visibility.outcome == 'success'\n"
            "        if: always() && steps.target_visibility.outcome == 'success' && "
            "steps.x.outcome == 'success'\n"
            "        if: ${{ !cancelled() && "
            "steps.target_visibility.outcome == 'success' }}\n"
            "        if: ${{ !cancelled() && "
            "steps.target_visibility.outcome == 'success' && "
            "(steps.x.outputs.y == 'true') }}\n"
            "        if: >-\n"
            "          !cancelled() && "
            "steps.target_visibility.outcome == 'success' &&\n"
            "          steps.x.outputs.y == 'true'\n"
            "        if: steps.x.outputs.y == 'true'\n"
            "    if: ${{ always() }}\n"
            "      # with `if: always()`\n",
            gated,
        )
        self.assertEqual(gated, tv.gate(gated))


# --- what a run published ---------------------------------------------------------


class RunTests(unittest.TestCase):
    JOBS = ["Plan the nightly sink", f"Nightly {OPEN}", "Shadow evaluation (advisory)"]
    ARTIFACTS = [
        "bandit-example-open-repo",
        "l9-semgrep-nightly-example-open-repo-123-1",
        "l9-core-analyze-receipt-123-1-nightly-full-suite-example-open-repo",
        "l9-nightly-shadow-123-1",
    ]

    def judge(
        self,
        jobs: list[str],
        artifacts: list[str],
        *,
        page: int = 100,
        **options: Any,
    ) -> tuple[bool, str, list[str]]:
        paths: list[str] = []

        def call(method: str, path: str, sent: object) -> tuple[int, object]:
            self.assertEqual(("GET", None), (method, sent))
            paths.append(path)
            key, names = (
                ("jobs", jobs) if "/jobs?" in path else ("artifacts", artifacts)
            )
            number = int(path.rsplit("page=", 1)[1])
            batch = names[(number - 1) * page : number * page]
            return 200, {key: [{"name": name} for name in batch]}

        with tempfile.TemporaryDirectory() as tmp:
            declaration = Path(tmp) / tv.DECLARATION
            declaration.parent.mkdir()
            declaration.write_text(json.dumps({"repositories": [entry(OPEN)]}))
            clean, line = tv.judge_run(
                "123", call, tv.Visibility(HOST, reader(**options)), Path(tmp)
            )
        return clean, line, paths

    def test_a_run_of_public_targets_is_clean(self) -> None:
        clean, line, paths = self.judge(self.JOBS, self.ARTIFACTS)
        self.assertTrue(clean, line)
        self.assertEqual(
            "3 job(s) and 4 artifact(s) name 1 repositories; 0 not proven public", line
        )
        # Every attempt: an earlier one's jobs stay readable.
        self.assertIn("/actions/runs/123/jobs?filter=all&per_page=100", paths[0])

    def test_a_private_job_name_fails_without_its_name(self) -> None:
        for answer in NOT_PUBLIC.values():
            clean, line, _ = self.judge(
                [*self.JOBS, f"Full suite {CLOSED}"],
                self.ARTIFACTS,
                answers={CLOSED: answer},
            )
            self.assertFalse(clean, line)
            self.assertIn("1 not proven public", line)
            self.assertNotIn("private-repo", line)

    def test_a_private_artifact_name_fails_though_no_job_names_it(self) -> None:
        for artifact in (
            "bandit-example-private-repo",
            "l9-sink-scan-key-" + "a" * 40 + "-1-example-private-repo",
            "l9-semgrep-nightly-example-private-repo-123-1",
            "l9-core-scope-shadow-123-1-nightly-full-suite-example-private.repo",
            # Not a prefix match of a public one.
            "bandit-example-open-repo-tools",
        ):
            with self.subTest(artifact=artifact):
                clean, line, _ = self.judge(self.JOBS, [*self.ARTIFACTS, artifact])
                self.assertFalse(clean, line)
                self.assertIn("1 not proven public", line)
                self.assertNotIn("private", line)

    def test_a_declared_target_that_went_private_fails(self) -> None:
        clean, line, _ = self.judge(
            ["Plan"], ["bandit-example-open-repo"], answers={OPEN: (404, None)}
        )
        self.assertFalse(clean, line)

    def test_every_page_is_read(self) -> None:
        jobs = [f"job {n}" for n in range(tv.PAGE_SIZE)] + [f"Nightly {CLOSED}"]
        clean, line, _ = self.judge(jobs, [], answers={CLOSED: (404, None)})
        self.assertFalse(clean, line)

    def test_a_private_host_has_nothing_to_judge(self) -> None:
        clean, _, paths = self.judge([f"Nightly {CLOSED}"], [], host_private=True)
        self.assertTrue(clean)
        self.assertEqual([], paths)

    def test_a_run_that_cannot_be_read_is_never_clean(self) -> None:
        for answer in ((403, None), (0, None), (200, {}), (200, None)):
            with self.subTest(answer=answer), self.assertRaises(tv.VisibilityError):
                tv.judge_run(
                    "1",
                    lambda *_, answer=answer: answer,
                    tv.Visibility(HOST, reader()),
                )
        for run_id in ("", "x", "1/../2", "1?x"):
            with self.subTest(run_id=run_id), self.assertRaises(tv.VisibilityError):
                tv.judge_run(
                    run_id, lambda *_: (200, {}), tv.Visibility(HOST, reader())
                )

    def test_the_command_fails_on_a_seeded_private_job(self) -> None:
        def transport(token: str, prefix: str) -> Any:
            del token, prefix

            def call(method: str, path: str, sent: object) -> tuple[int, object]:
                del method, sent
                if "/jobs?" in path:
                    return 200, {"jobs": [{"name": f"Nightly {CLOSED}"}]}
                return 200, {"artifacts": []}

            return call

        for answers, code in (({CLOSED: (404, None)}, 1), ({}, 0)):
            out = io.StringIO()
            with (
                self.subTest(code=code),
                github(answers=answers),
                mock.patch.object(tv.nightly_apply, "http_transport", transport),
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(code, tv.main(["run", "--run-id", "5"]))
            self.assertNotIn("private-repo", out.getvalue())
            self.assertEqual(code == 1, "::error" in out.getvalue())


class MatrixTests(unittest.TestCase):
    def run_matrix(self, matrix: str, **options: Any) -> tuple[int, str]:
        out = io.StringIO()
        with (
            github(**options),
            mock.patch.dict("os.environ", {tv.MATRIX_ENV: matrix}),
            contextlib.redirect_stdout(out),
        ):
            return tv.main(["matrix"]), out.getvalue()

    def test_a_matrix_of_public_targets_passes(self) -> None:
        legs = [{**entry(OPEN), "run_id": str(n)} for n in range(3)]
        code, output = self.run_matrix(json.dumps({"include": legs}))
        self.assertEqual(0, code, output)

    def test_one_target_not_proven_public_refuses_it_all(self) -> None:
        for leg, answers in (
            (entry(CLOSED), {CLOSED: (404, None)}),
            (entry(CLOSED, True), {}),
            ({"repository": CLOSED}, {}),
        ):
            with self.subTest(leg=leg):
                code, output = self.run_matrix(
                    json.dumps({"include": [entry(OPEN), entry(CLOSED), leg]}),
                    answers=answers,
                )
                self.assertEqual(1, code, output)
                self.assertNotIn("private-repo", output)

    def test_a_private_host_takes_any_matrix(self) -> None:
        code, output = self.run_matrix(
            json.dumps({"include": [entry(CLOSED, True)]}), host_private=True
        )
        self.assertEqual(0, code, output)

    def test_what_is_not_a_matrix_is_refused_without_its_text(self) -> None:
        for matrix in ("", "{}", "[]", '{"include": [{"x": 1}]}', "private-repo"):
            with self.subTest(matrix=matrix):
                code, output = self.run_matrix(matrix)
                self.assertEqual(2, code)
                self.assertNotIn("private-repo", output)


class TextTests(unittest.TestCase):
    """The last look at a step summary before it is published."""

    KNOWN = (OPEN, CLOSED, "example/.dotted")

    def judge(self, text: str, **options: Any) -> tuple[int, int]:
        return tv.judge_text(text, self.KNOWN, tv.Visibility(HOST, reader(**options)))

    def test_a_private_name_is_found_in_either_form(self) -> None:
        closed = {CLOSED: (404, None), "example/unknown-repo": (404, None)}
        for text in (
            f'"repository": "{CLOSED}",',
            f"see {CLOSED.upper()}.",
            "tested private-repo today",
            "example/unknown-repo",
        ):
            with self.subTest(text=text):
                self.assertEqual((1, 1), self.judge(text, answers=closed))

    def test_what_names_nothing_private_passes(self) -> None:
        closed = {CLOSED: (404, None)}
        for text, named in (
            (f"{OPEN} open-repo", 1),
            ("my-private-repo private-repo-tools private-repo.x", 0),
            (".github/workflows/deep-plan.yml example/*", 0),
            ('"repository_id": 4242', 0),
        ):
            with self.subTest(text=text):
                self.assertEqual((named, 0), self.judge(text, answers=closed))

    def test_the_command_refuses_a_file_and_prints_counts(self) -> None:
        member = "Quantum-L9/l9-ci-sdk"
        for answers, code in (({}, 0), ({member: (404, None)}, 1)):
            out = io.StringIO()
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "summary"
                path.write_text("| l9-ci-sdk | DISPATCHED |", encoding="utf-8")
                with (
                    self.subTest(code=code),
                    github("Quantum-L9/l9-ci-core", answers=answers),
                    contextlib.redirect_stdout(out),
                ):
                    self.assertEqual(code, tv.main(["text", str(path)]))
                    self.assertEqual(2, tv.main(["text", str(Path(tmp) / "none")]))
            self.assertNotIn("l9-ci-sdk", out.getvalue())
            self.assertEqual(1 + code, out.getvalue().count("::error"))


# --- every workflow -----------------------------------------------------------------


@functools.cache
def workflows() -> dict[str, dict[Any, Any]]:
    # yaml.safe_load resolves promotion-canary.yml's step aliases.
    return {
        path.name: yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted(WORKFLOWS.glob("*.yml"))
    }


def target_jobs(document: Mapping[Any, Any]) -> dict[str, dict[str, Any]]:
    """The jobs that read another repository per matrix entry."""
    found = {}
    for name, job in document["jobs"].items():
        text = json.dumps(job)
        if "matrix.private" in text or (
            "matrix.repository" in text and "L9_GITHUB_READ_TOKEN" in text
        ):
            found[name] = job
    return found


class WorkflowTests(unittest.TestCase):
    #: The planners that pass their targets through ``target_visibility.select``.
    PLANNERS = {
        "nightly-sink.yml": "tools/nightly_sink.py plan",
        "nightly-full-suite.yml": "tools/nightly_sink.py plan",
        "promotion-canary.yml": "tools/promotion_canary.py plan",
        "pr-failure-harvest.yml": "tools/pr_failure_harvest.py plan",
    }

    def test_every_per_target_workflow_takes_its_matrix_from_a_filtered_plan(
        self,
    ) -> None:
        found = {n: target_jobs(d) for n, d in workflows().items()}
        # A new workflow that reads targets with the organization's token must
        # plan them through the same filter, and is then added here.
        self.assertEqual(
            set(self.PLANNERS), {name for name, jobs in found.items() if jobs}
        )
        for name, planner in self.PLANNERS.items():
            document = workflows()[name]
            plan = document["jobs"]["plan"]
            self.assertTrue(
                any(planner in str(step.get("run", "")) for step in plan["steps"]), name
            )
            for job_name, job in found[name].items():
                with self.subTest(workflow=name, job=job_name):
                    needs = job["needs"]
                    self.assertIn("plan", [needs] if isinstance(needs, str) else needs)
                    self.assertEqual(
                        "${{ fromJSON(needs.plan.outputs.matrix) }}",
                        job["strategy"]["matrix"],
                    )

    def test_each_planner_selects_before_it_resolves_or_names_a_target(self) -> None:
        for tool, before in (
            ("nightly_sink.py", "pc.resolve(entry"),
            ("promotion_canary.py", "resolve(entry, dict(os.environ))"),
            ("pr_failure_harvest.py", "transport_for(repository, private)"),
        ):
            text = (ROOT / "tools" / tool).read_text(encoding="utf-8")
            with self.subTest(tool=tool):
                self.assertEqual(1, text.count("target_visibility.select("))
                self.assertLess(
                    text.index("target_visibility.select("), text.index(before)
                )

    def test_every_leg_refuses_first_and_nothing_runs_after_a_refusal(self) -> None:
        [expected] = yaml.safe_load("steps:\n" + tv.LEG_STEP)["steps"]
        legs = 0
        for name, document in workflows().items():
            for job_name, job in target_jobs(document).items():
                if "uses" in job:
                    continue
                legs += 1
                with self.subTest(workflow=name, job=job_name):
                    self.assertEqual(expected, job["steps"][0])
                    self.assertNotIn("secrets.", json.dumps(job["steps"][0]))
                    # Nothing outside the steps hands the leg a secret either.
                    self.assertNotIn("secrets.", json.dumps(job.get("env", {})))
                    for step in job["steps"][1:]:
                        condition = str(step.get("if", ""))
                        if re.search(r"\b(always|cancelled|failure)\(\)", condition):
                            self.assertIn(tv.LEG_PASSED, condition, step.get("name"))
                            self.assertNotIn("||", condition.split(tv.LEG_PASSED)[0])
        self.assertGreaterEqual(legs, 10)

    def test_a_leg_that_calls_a_workflow_waits_for_the_matrix_refusal(self) -> None:
        jobs = workflows()["pr-failure-harvest.yml"]["jobs"]
        self.assertIn("uses", jobs["harvest"])
        self.assertEqual(["plan", "public_targets"], jobs["harvest"]["needs"])
        # No status function: a refusal skips every leg.
        self.assertEqual("needs.plan.outputs.matrix != ''", jobs["harvest"]["if"])
        guard = jobs["public_targets"]
        self.assertEqual("plan", guard["needs"])
        step = guard["steps"][-1]
        self.assertIn("tools/target_visibility.py matrix", step["run"])
        self.assertEqual("${{ needs.plan.outputs.matrix }}", step["env"][tv.MATRIX_ENV])
        self.assertNotIn("secrets.", json.dumps(guard))

    def test_both_nightlies_end_by_reading_their_own_run_back(self) -> None:
        for name in ("nightly-sink.yml", "nightly-full-suite.yml"):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            jobs = yaml.safe_load(text)["jobs"]
            with self.subTest(workflow=name):
                audit = jobs["public_targets"]
                others = [job for job in jobs if job != "public_targets"]
                self.assertEqual(others, audit["needs"])
                self.assertTrue(text.endswith(tv.run_audit_job(others)))
                self.assertTrue(audit["if"].startswith("always() && "))
                self.assertNotIn("secrets.", json.dumps(audit))

    def test_the_run_listeners_judge_the_run_before_they_read_it(self) -> None:
        documents = workflows()
        feedback = documents["core-nightly-feedback.yml"]["jobs"]
        self.assertEqual("public_targets", feedback["feedback"]["needs"])
        self.assertEqual(feedback["feedback"]["if"], feedback["public_targets"]["if"])
        self.assertNotIn("secrets.", json.dumps(feedback["public_targets"]))
        self.assertIn(
            "tools/target_visibility.py run",
            feedback["public_targets"]["steps"][-1]["run"],
        )
        steps = documents["nightly-remediation-items.yml"]["jobs"]["core"]["steps"]
        self.assertTrue(steps[0]["uses"].startswith("actions/checkout@"))
        self.assertIn("tools/target_visibility.py run", steps[1]["run"])
        self.assertNotIn("if", steps[1])
        # So a refusal stops every later step.
        for step in steps[2:]:
            self.assertNotRegex(str(step.get("if", "")), r"always|cancelled|failure")

    def test_every_artifact_a_leg_uploads_carries_a_name_the_audit_reads(self) -> None:
        """The audit finds a target by its slug, so a leg's artifact must carry it."""
        carries = re.compile(
            r"matrix\.slug|steps\.names\.outputs\['artifact-name'\]"
            r"|steps\.runtime\.outputs\['matrix-id'\]"
            r"|steps\.receipt_id\.outputs\.matrix-id"
        )
        for name, leg in (
            ("nightly-sink.yml", "sink"),
            ("nightly-full-suite.yml", "suite"),
        ):
            for step in workflows()[name]["jobs"][leg]["steps"]:
                if str(step.get("uses", "")).startswith("actions/upload-artifact@"):
                    with self.subTest(workflow=name, step=step["name"]):
                        self.assertRegex(step["with"]["name"], carries)


if __name__ == "__main__":
    unittest.main()

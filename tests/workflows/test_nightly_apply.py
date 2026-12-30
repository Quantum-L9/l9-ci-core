"""Nightly apply (switch default closed) and Core's deep receipt gate.

Apply dispatches an ELIGIBLE repository's admitted deep entrypoint through
workflow_dispatch and nothing else. The four contract cases: an unchanged
repository is skipped, a changed repository is dispatched once, a repeat run
is deduped, and an unknown permission or history dispatches nothing.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
import unittest.mock as mock
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import nightly_apply as apply  # noqa: E402
import nightly_dispatch as nightly  # noqa: E402

EVALUATED = datetime(2026, 11, 20, 7, 17, tzinfo=timezone.utc)
SLOT = "2026-11-20"
HEAD = "c" * 40
OLD = "d" * 40
OPEN = {apply.SWITCH_ENV: "open"}
REPO = "Quantum-L9/alpha"
WORKFLOW = ".github/workflows/deep-plan.yml"
CONTRACT = "alpha-deep/v1"
BASE = "/repos/Quantum-L9/alpha"
PROJECTION = nightly.RegistryProjection(("Quantum-L9/l9-ci-core", REPO), "e" * 40)
ENTRIES = (
    nightly.DeepEntrypoint(
        "Quantum-L9/l9-ci-core",
        ".github/workflows/nightly-deep.yml",
        "core-deep/v1",
        "self",
    ),
    nightly.DeepEntrypoint(REPO, WORKFLOW, CONTRACT, "dispatch"),
)


class FakeGitHub:
    """In-memory REST surface for one repository. Records every call."""

    def __init__(
        self,
        *,
        head: str = HEAD,
        committed: str = "2026-11-20T03:00:00Z",
        runs: list[dict[str, object]] | None = None,
        repo_status: int = 200,
        workflow_status: int = 200,
        runs_status: int = 200,
        dispatch_status: int = 204,
    ) -> None:
        self.head = head
        self.committed = committed
        self.runs = runs if runs is not None else []
        self.repo_status = repo_status
        self.workflow_status = workflow_status
        self.runs_status = runs_status
        self.dispatch_status = dispatch_status
        self.calls: list[tuple[str, str]] = []
        self.dispatched: list[Mapping[str, object]] = []

    def __call__(
        self, method: str, path: str, body: Mapping[str, object] | None
    ) -> tuple[int, object]:
        self.calls.append((method, path))
        if method == "POST":
            if path != f"{BASE}/actions/workflows/deep-plan.yml/dispatches":
                raise AssertionError(path)
            assert body is not None
            self.dispatched.append(body)
            if self.dispatch_status in {200, 204}:
                inputs = body["inputs"]
                assert isinstance(inputs, dict)
                self.runs.insert(
                    0,
                    {
                        "id": 900 + len(self.dispatched),
                        "display_title": (
                            f"deep apply {inputs['utc_slot']} "
                            f"{inputs['deep_contract']} {inputs['dispatch_key']}"
                        ),
                        "head_sha": inputs["expected_sha"],
                        "conclusion": None,
                        "status": "queued",
                    },
                )
            return self.dispatch_status, None
        if path == BASE:
            return self.repo_status, {
                "id": 41,
                "default_branch": "main",
                "archived": False,
                "disabled": False,
                "fork": False,
            }
        if path == f"{BASE}/commits/main":
            return 200, {
                "sha": self.head,
                "commit": {"committer": {"date": self.committed}},
            }
        if path == f"{BASE}/actions/workflows/deep-plan.yml":
            return self.workflow_status, {"state": "active"}
        if path.startswith(f"{BASE}/actions/workflows/deep-plan.yml/runs?"):
            return self.runs_status, {"workflow_runs": list(self.runs)}
        raise AssertionError(path)


def success(sha: str, slot: str = "2026-11-19") -> dict[str, object]:
    return {
        "id": 7,
        "display_title": f"deep apply {slot} {CONTRACT} nd1-{'0' * 40}",
        "head_sha": sha,
        "conclusion": "success",
        "status": "completed",
    }


def run(
    github: FakeGitHub,
    env: Mapping[str, str] = OPEN,
    *,
    evaluated: datetime = EVALUATED,
) -> dict[str, object]:
    return apply.apply_plan(
        PROJECTION, ENTRIES, env=env, transport=github, evaluated_at=evaluated
    )


def only_row(result: Mapping[str, object]) -> Mapping[str, object]:
    rows = result["rows"]
    assert isinstance(rows, list)
    assert len(rows) == 1
    row = rows[0]
    assert isinstance(row, dict)
    return row


class SwitchTests(unittest.TestCase):
    def test_switch_defaults_closed_and_reads_nothing(self) -> None:
        for env in (
            {},
            {apply.SWITCH_ENV: ""},
            {apply.SWITCH_ENV: "true"},
            {apply.SWITCH_ENV: "OPEN"},
            {apply.SWITCH_ENV: "open "},
        ):
            with self.subTest(env=env):
                github = FakeGitHub()
                result = run(github, env)
                self.assertEqual("APPLY_CLOSED", result["status"])
                self.assertEqual("closed", result["switch"])
                self.assertEqual(0, result["dispatch_count"])
                self.assertEqual([], github.calls)
                self.assertEqual(1, apply.apply_exit_code(result))

    def test_open_switch_without_a_credential_fails_closed(self) -> None:
        result = apply.apply_plan(
            PROJECTION, ENTRIES, env=OPEN, transport=None, evaluated_at=EVALUATED
        )
        self.assertEqual("UNKNOWN_PERMISSION", result["status"])
        self.assertEqual(0, result["dispatch_count"])
        self.assertEqual(1, apply.apply_exit_code(result))

    def test_only_the_dispatch_workflow_opens_apply_with_an_app_token(self) -> None:
        # Operator decision 2026-11-20 (docs/nightly-deep-consumer-contract.md "Opening apply"): apply is open in
        # org-nightly-dispatch.yml alone, with an installation token minted for
        # the l9-nightly-dispatch GitHub App, never a PAT.
        opener = "org-nightly-dispatch.yml"
        for workflow in (ROOT / ".github" / "workflows").glob("*.yml"):
            text = workflow.read_text(encoding="utf-8")
            if workflow.name == opener:
                continue
            with self.subTest(workflow=workflow.name):
                self.assertNotIn(apply.SWITCH_ENV, text)
                self.assertNotIn(apply.DISPATCH_TOKEN_ENV, text)
                self.assertNotIn("nightly_apply.py apply", text)
        document = yaml.safe_load(
            (ROOT / ".github" / "workflows" / opener).read_text(encoding="utf-8")
        )
        steps = document["jobs"]["apply"]["steps"]
        [run] = [s for s in steps if "nightly_apply.py apply" in str(s.get("run", ""))]
        self.assertEqual("open", run["env"][apply.SWITCH_ENV])
        self.assertEqual(
            "${{ steps.token.outputs.token }}", run["env"][apply.DISPATCH_TOKEN_ENV]
        )
        self.assertEqual("", run["env"]["GITHUB_TOKEN"])
        self.assertEqual("", run["env"]["GH_TOKEN"])
        # The dispatch step mints the tokens of repositories no log may name.
        self.assertEqual("${{ vars.L9_NIGHTLY_APP_ID }}", run["env"][apply.APP_ID_ENV])
        self.assertEqual(
            "${{ secrets.L9_NIGHTLY_APP_PRIVATE_KEY }}", run["env"][apply.APP_KEY_ENV]
        )
        [scope] = [s for s in steps if s.get("id") == "scope"]
        self.assertIn("tools/nightly_apply.py scope", scope["run"])
        self.assertEqual(
            {"L9_VISIBILITY_TOKEN": "${{ github.token }}"},
            scope["env"],
        )
        [token] = [s for s in steps if s.get("id") == "token"]
        self.assertRegex(
            token["uses"], r"^actions/create-github-app-token@[0-9a-f]{40}$"
        )
        self.assertEqual("${{ vars.L9_NIGHTLY_APP_ID }}", token["with"]["app-id"])
        self.assertEqual(
            "${{ secrets.L9_NIGHTLY_APP_PRIVATE_KEY }}", token["with"]["private-key"]
        )
        self.assertEqual(
            "${{ steps.scope.outputs.repositories }}", token["with"]["repositories"]
        )
        permissions = {
            k: v for k, v in token["with"].items() if k.startswith("permission-")
        }
        self.assertEqual(
            {"permission-actions": "write", "permission-contents": "read"}, permissions
        )
        # The private key is the workflow's only secret: no PAT anywhere.
        text = (ROOT / ".github" / "workflows" / opener).read_text(encoding="utf-8")
        self.assertEqual(
            ["secrets.L9_NIGHTLY_APP_PRIVATE_KEY"],
            sorted(set(re.findall(r"secrets\.[A-Za-z0-9_]+", text))),
        )


class ApplyTests(unittest.TestCase):
    def test_unchanged_repository_is_skipped(self) -> None:
        github = FakeGitHub(runs=[success(HEAD)])
        row = only_row(run(github))
        self.assertEqual("SKIPPED_ALREADY_TESTED", row["verdict"])
        self.assertEqual([], github.dispatched)
        quiet = FakeGitHub(committed="2026-11-01T00:00:00Z", runs=[success(HEAD)])
        self.assertEqual("SKIPPED_INACTIVE", only_row(run(quiet))["verdict"])
        self.assertEqual([], quiet.dispatched)

    def test_changed_repository_is_dispatched_once(self) -> None:
        github = FakeGitHub(runs=[success(OLD)])
        result = run(github)
        row = only_row(result)
        self.assertEqual("DISPATCHED", row["verdict"])
        self.assertEqual(1, result["dispatch_count"])
        self.assertEqual(0, apply.apply_exit_code(result))
        self.assertEqual(1, len(github.dispatched))
        body = github.dispatched[0]
        self.assertEqual("main", body["ref"])
        inputs = body["inputs"]
        assert isinstance(inputs, dict)
        self.assertEqual(
            {
                "expected_sha": HEAD,
                "utc_slot": SLOT,
                "deep_contract": CONTRACT,
                "dispatch_key": nightly.dispatch_key(
                    repository_id=41, slot=SLOT, workflow=WORKFLOW, contract=CONTRACT
                ),
                "mode": "apply",
            },
            inputs,
        )
        # The self-scheduled Core entrypoint is never dispatched by apply.
        self.assertNotIn("l9-ci-core", " ".join(path for _, path in github.calls))

    def test_changed_outside_the_window_is_still_dispatched(self) -> None:
        github = FakeGitHub(committed="2026-11-01T00:00:00Z", runs=[success(OLD)])
        self.assertEqual("DISPATCHED", only_row(run(github))["verdict"])

    def test_repeat_run_is_deduped(self) -> None:
        github = FakeGitHub(runs=[success(OLD)])
        first = run(github)
        self.assertEqual(1, first["dispatch_count"])
        second = run(github)
        row = only_row(second)
        self.assertEqual("SKIPPED_DUPLICATE", row["verdict"])
        self.assertEqual(0, second["dispatch_count"])
        self.assertEqual(1, len(github.dispatched))
        self.assertEqual(0, apply.apply_exit_code(second))

    def test_unknown_permission_or_history_fails_closed(self) -> None:
        cases = {
            "repository_forbidden": (
                FakeGitHub(repo_status=403),
                "UNKNOWN_PERMISSION",
            ),
            "workflow_missing": (
                FakeGitHub(workflow_status=404),
                "UNKNOWN_PERMISSION",
            ),
            "repository_unreadable": (
                FakeGitHub(repo_status=500),
                "UNKNOWN_ACTIVITY",
            ),
            "history_unreadable": (
                FakeGitHub(runs_status=502),
                "UNKNOWN_RUN_HISTORY",
            ),
        }
        for name, (github, verdict) in cases.items():
            with self.subTest(name=name):
                result = run(github)
                row = only_row(result)
                self.assertEqual(verdict, row["verdict"])
                self.assertIs(True, row["alert"])
                self.assertEqual(0, result["dispatch_count"])
                self.assertEqual([], github.dispatched)
                self.assertEqual(1, apply.apply_exit_code(result))

    def test_refused_dispatch_is_an_alert(self) -> None:
        github = FakeGitHub(runs=[success(OLD)], dispatch_status=403)
        result = run(github)
        row = only_row(result)
        self.assertEqual("DISPATCH_REFUSED", row["verdict"])
        self.assertEqual(0, result["dispatch_count"])
        self.assertEqual(1, apply.apply_exit_code(result))

    def test_unprojected_entrypoint_is_not_read(self) -> None:
        github = FakeGitHub()
        result = apply.apply_plan(
            nightly.RegistryProjection(("Quantum-L9/l9-ci-core",), "e" * 40),
            ENTRIES,
            env=OPEN,
            transport=github,
            evaluated_at=EVALUATED,
        )
        self.assertEqual("SKIPPED_NOT_PROJECTED", only_row(result)["verdict"])
        self.assertEqual([], github.calls)

    def test_run_name_parser(self) -> None:
        self.assertEqual(
            ("apply", SLOT, CONTRACT, "nd1-x"),
            apply.parse_run_name(f"deep apply {SLOT} {CONTRACT} nd1-x"),
        )
        for title in (None, "CI Pipeline", "deep apply x", "ship apply a b c"):
            with self.subTest(title=title):
                self.assertIsNone(apply.parse_run_name(title))


class ReceiptGateTests(unittest.TestCase):
    SHA = "f" * 40

    def transport(self, status: int, runs: list[dict[str, object]]) -> apply.Transport:
        def call(
            method: str, path: str, body: Mapping[str, object] | None
        ) -> tuple[int, object]:
            self.assertEqual("GET", method)
            self.assertTrue(
                path.startswith(
                    "/repos/Quantum-L9/l9-ci-core/actions/workflows/"
                    "nightly-deep.yml/runs?"
                )
            )
            self.assertIn(f"head_sha={self.SHA}", path)
            self.assertIn("event=schedule", path)
            self.assertIn("status=success", path)
            return status, {"workflow_runs": runs}

        return call

    def test_head_with_a_successful_scheduled_run_skips(self) -> None:
        runs: list[dict[str, object]] = [
            {
                "id": 5,
                "head_sha": self.SHA,
                "conclusion": "success",
                "event": "schedule",
            }
        ]
        decision = apply.receipt_decision(
            self.transport(200, runs), sha=self.SHA, run_id=6
        )
        self.assertEqual((False, "successful_receipt:run:5"), decision)

    def test_anything_short_of_proof_runs_the_suite(self) -> None:
        own = [
            {
                "id": 6,
                "head_sha": self.SHA,
                "conclusion": "success",
                "event": "schedule",
            }
        ]
        other_sha = [
            {
                "id": 5,
                "head_sha": "0" * 40,
                "conclusion": "success",
                "event": "schedule",
            }
        ]
        dispatched = [
            {
                "id": 5,
                "head_sha": self.SHA,
                "conclusion": "success",
                "event": "workflow_dispatch",
            }
        ]
        cases = {
            "none": (self.transport(200, []), "no_successful_receipt"),
            "own_run": (self.transport(200, own), "no_successful_receipt"),
            "other_sha": (self.transport(200, other_sha), "no_successful_receipt"),
            "dispatch": (self.transport(200, dispatched), "no_successful_receipt"),
            "unreadable": (
                self.transport(403, []),
                "receipt_unknown:history_status:403",
            ),
            "no_token": (None, "receipt_unknown:no_token"),
        }
        for name, (transport, reason) in cases.items():
            with self.subTest(name=name):
                self.assertEqual(
                    (True, reason),
                    apply.receipt_decision(transport, sha=self.SHA, run_id=6),
                )
        self.assertEqual(
            (True, "receipt_unknown:malformed_sha"),
            apply.receipt_decision(self.transport(200, []), sha="HEAD", run_id=6),
        )

    def test_transport_refuses_paths_outside_its_prefix(self) -> None:
        call = apply.http_transport("t", "/repos/Quantum-L9/l9-ci-core/actions/")
        for path in (
            "/orgs/Quantum-L9/repos",
            "/repos/Quantum-L9/l9-ci-core/actions/../../other",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                call("GET", path, None)


class _Response:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, _limit: int) -> bytes:
        return self._body


class _Opener:
    def __init__(self, outcome: object) -> None:
        self.outcome = outcome
        self.requests: list[object] = []

    def open(self, request: object, timeout: int) -> _Response:
        self.requests.append(request)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        assert isinstance(self.outcome, _Response)
        return self.outcome


class TransportTests(unittest.TestCase):
    PREFIX = "/repos/Quantum-L9/"

    def call(self, outcome: object) -> tuple[tuple[int, object], _Opener]:
        opener = _Opener(outcome)
        with mock.patch.object(
            apply.urllib.request, "build_opener", return_value=opener
        ):
            transport = apply.http_transport("tok", self.PREFIX)
            result = transport("POST", "/repos/Quantum-L9/a/x", {"ref": "main"})
        return result, opener

    def test_json_body_is_parsed_and_headers_are_set(self) -> None:
        result, opener = self.call(_Response(200, b'{"ok": true}'))
        self.assertEqual((200, {"ok": True}), result)
        request = opener.requests[0]
        assert isinstance(request, apply.urllib.request.Request)
        self.assertEqual(
            "https://api.github.com/repos/Quantum-L9/a/x", request.full_url
        )
        self.assertEqual("Bearer tok", request.get_header("Authorization"))
        self.assertEqual(b'{"ref": "main"}', request.data)

    def test_empty_error_and_unparseable_responses(self) -> None:
        self.assertEqual((204, None), self.call(_Response(204, b""))[0])
        self.assertEqual((0, None), self.call(_Response(200, b"not json"))[0])
        refused = urllib.error.HTTPError("u", 403, "no", {}, None)  # type: ignore[arg-type]
        self.assertEqual((403, None), self.call(refused)[0])
        self.assertEqual((0, None), self.call(urllib.error.URLError("down"))[0])
        self.assertEqual((0, None), self.call(TimeoutError())[0])

    def test_a_refusal_returns_githubs_json_reason_when_it_gives_one(self) -> None:
        # GitHub explains a refusal in the body; a caller can then say why.
        import io

        body = io.BytesIO(b'{"message": "Resource not accessible by integration"}')
        refused = urllib.error.HTTPError("u", 403, "no", {}, body)  # type: ignore[arg-type]
        self.assertEqual(
            (403, {"message": "Resource not accessible by integration"}),
            self.call(refused)[0],
        )
        unreadable = urllib.error.HTTPError("u", 502, "no", {}, io.BytesIO(b"<html>"))  # type: ignore[arg-type]
        self.assertEqual((502, None), self.call(unreadable)[0])

    def test_redirects_are_refused(self) -> None:
        handler = apply._NoRedirect()
        request = apply.urllib.request.Request("https://api.github.com/x")
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(request, None, 302, "Found", {}, "https://e.x")


class HistoryTests(unittest.TestCase):
    def test_latest_successful_apply_under_the_contract_wins(self) -> None:
        runs: list[object] = [
            {
                "display_title": f"deep apply {SLOT} {CONTRACT} k3",
                "conclusion": "failure",
                "head_sha": HEAD,
            },
            {
                "display_title": f"deep plan {SLOT} {CONTRACT} k2",
                "conclusion": "success",
                "head_sha": HEAD,
            },
            {
                "display_title": f"deep apply {SLOT} other/v1 k1",
                "conclusion": "success",
                "head_sha": HEAD,
            },
            {"display_title": "CI Pipeline", "conclusion": "success"},
            {
                "display_title": f"deep apply {SLOT} {CONTRACT} k0",
                "conclusion": "success",
                "head_sha": OLD,
            },
        ]
        self.assertEqual(
            (["k3", "k2", "k1", "k0"], OLD), apply.history_from_runs(runs, CONTRACT)
        )
        self.assertIsNone(apply.history_from_runs(["bad"], CONTRACT))

    def test_malformed_history_is_unknown(self) -> None:
        github = FakeGitHub()
        github.runs = ["not-a-run"]  # type: ignore[list-item]
        self.assertEqual("UNKNOWN_RUN_HISTORY", only_row(run(github))["verdict"])

    def test_inactive_entrypoint_is_unknown_permission(self) -> None:
        github = FakeGitHub()
        original = github.__call__

        def inactive(
            method: str, path: str, body: Mapping[str, object] | None
        ) -> tuple[int, object]:
            if path == f"{BASE}/actions/workflows/deep-plan.yml":
                return 200, {"state": "disabled_manually"}
            return original(method, path, body)

        result = apply.apply_plan(
            PROJECTION, ENTRIES, env=OPEN, transport=inactive, evaluated_at=EVALUATED
        )
        self.assertEqual("UNKNOWN_PERMISSION", only_row(result)["verdict"])


class CommandTests(unittest.TestCase):
    def run_main(self, argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(out):
            code = apply.main(argv)
        return code, out.getvalue()

    def test_receipt_outside_a_schedule_runs_and_records_why(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            summary = Path(tmp) / "summary"
            code, printed = self.run_main(
                ["receipt", "--sha", "f" * 40, "--run-id", "1"],
                {
                    "EVENT_NAME": "workflow_dispatch",
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_STEP_SUMMARY": str(summary),
                },
            )
            self.assertEqual(0, code)
            self.assertIn("run=true", printed)
            self.assertEqual(
                "run=true\nreason=not_scheduled:workflow_dispatch\n",
                output.read_text(encoding="utf-8"),
            )
            self.assertIn("runs the suite", summary.read_text(encoding="utf-8"))

    def test_scheduled_receipt_without_a_token_runs(self) -> None:
        code, printed = self.run_main(
            ["receipt", "--sha", "f" * 40, "--run-id", "1"],
            {"EVENT_NAME": "schedule"},
        )
        self.assertEqual(0, code)
        self.assertIn("reason=receipt_unknown:no_token", printed)

    def test_scheduled_receipt_reads_history_with_the_token(self) -> None:
        seen: list[str] = []

        def fake(token: str, prefix: str) -> apply.Transport:
            seen.append(prefix)

            def call(
                method: str, path: str, body: Mapping[str, object] | None
            ) -> tuple[int, object]:
                return 200, {
                    "workflow_runs": [
                        {
                            "id": 4,
                            "head_sha": "f" * 40,
                            "conclusion": "success",
                            "event": "schedule",
                        }
                    ]
                }

            return call

        with mock.patch.object(apply, "http_transport", fake):
            code, printed = self.run_main(
                ["receipt", "--sha", "f" * 40, "--run-id", "9"],
                {"EVENT_NAME": "schedule", apply.RECEIPT_TOKEN_ENV: "t"},
            )
        self.assertEqual(0, code)
        self.assertIn("run=false", printed)
        self.assertEqual(["/repos/Quantum-L9/l9-ci-core/actions/"], seen)

    def test_apply_command_is_closed_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, printed = self.run_main(
                ["apply", "--evaluated-at", "2026-11-20T07:17:00Z"],
                {"RUNNER_TEMP": tmp, apply.DISPATCH_TOKEN_ENV: "t"},
            )
            self.assertEqual(1, code)
            self.assertIn("status=APPLY_CLOSED switch=closed dispatch_count=0", printed)
            written = json.loads(
                (Path(tmp) / apply.APPLY_RESULT_NAME).read_text(encoding="utf-8")
            )
        self.assertEqual("APPLY_CLOSED", written["status"])

    def test_apply_command_fails_on_an_unreadable_input(self) -> None:
        with mock.patch.object(
            apply.planner,
            "load_registry_projection",
            side_effect=nightly.FixtureError("gone"),
        ):
            code, _ = self.run_main(["apply"], {})
        self.assertEqual(2, code)


class EntrypointLoaderTests(unittest.TestCase):
    def load(self, entries: object, schema: str = nightly.ENTRYPOINTS_SCHEMA) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "e.json"
            path.write_text(
                json.dumps({"schema": schema, "entrypoints": entries}),
                encoding="utf-8",
            )
            nightly.load_entrypoints(path)

    def test_committed_entrypoints_load(self) -> None:
        entries = nightly.load_entrypoints()
        self.assertEqual("self", entries[0].scheduling)
        self.assertEqual("Quantum-L9/l9-ci-core", entries[0].repository)
        self.assertTrue(
            all(entry.scheduling == "dispatch" for entry in entries[1:]),
            "only Core may schedule its own deep suite",
        )
        admitted = {(entry.repository, entry.workflow) for entry in entries}
        for repository in (
            "Quantum-L9/l9-ci-debt-intelligence",
            "Quantum-L9/l9-ci-debt-lsp",
            "Quantum-L9/l9-ci-debt-resolver",
        ):
            self.assertIn((repository, ".github/workflows/deep-plan.yml"), admitted)

    def test_malformed_entrypoints_are_refused(self) -> None:
        good = {
            "repository": REPO,
            "workflow": WORKFLOW,
            "contract": CONTRACT,
            "scheduling": "dispatch",
        }
        cases: dict[str, object] = {
            "not_list": {"a": 1},
            "not_object": ["x"],
            "repository": [dict(good, repository="alpha")],
            "workflow_dir": [dict(good, workflow="ci/deep.yml")],
            "workflow_nested": [dict(good, workflow=".github/workflows/a/b.yml")],
            "workflow_suffix": [dict(good, workflow=".github/workflows/deep.sh")],
            "contract": [dict(good, contract="bad contract")],
            "scheduling": [dict(good, scheduling="cron")],
            "self_not_core": [dict(good, scheduling="self")],
            "duplicate": [good, good],
        }
        for name, entries in cases.items():
            with self.subTest(name=name), self.assertRaises(nightly.FixtureError):
                self.load(entries)
        with self.assertRaises(nightly.FixtureError):
            self.load([good], schema="other")


class _Fleet:
    """GitHub as every credential of one apply sees it: a public and a private one.

    ``connect`` stands in for ``nightly_apply.http_transport``, which the
    visibility rule, the App and both dispatch paths share.
    """

    OPEN_REPO = REPO
    CLOSED_REPO = "Quantum-L9/private-repo"
    CLOSED_ID = 4242
    CLOSED_CONTRACT = "hidden-deep/v1"

    def __init__(self, **options: object) -> None:
        self.visible = options.pop("visible", (404, {"message": "Not Found"}))
        self.mint = options.pop("mint", 201)
        self.reached = options.pop("reached", self.CLOSED_ID)
        self.entrypoint = options.pop(
            "entrypoint", f"# {self.CLOSED_CONTRACT}\nx:-{self.CLOSED_CONTRACT}\n"
        )
        self.raises = options.pop("raises", None)
        self.head = str(options.pop("head", HEAD))
        self.runs = options.pop("runs", [])
        self.workflow_status = options.pop("workflow_status", 200)
        self.dispatch_status = options.pop("dispatch_status", 204)
        assert not options, options
        self.public = FakeGitHub(runs=[success(OLD)])
        self.minted: list[object] = []
        self.dispatched: list[Mapping[str, object]] = []
        self.revoked: list[str] = []

    def connect(self, token: str, prefix: str) -> apply.Transport:
        def call(
            method: str, path: str, body: Mapping[str, object] | None
        ) -> tuple[int, object]:
            if not path.startswith(prefix):
                raise AssertionError((prefix, path))
            if token == "job":
                return self.visibility(path)
            if token == "app-token":
                return self.public(method, path, body)
            if token == "private-token":
                return self.private(method, path, body)
            return self.app(token, method, path, body)

        return call

    def visibility(self, path: str) -> tuple[int, object]:
        name = path.removeprefix("/repos/")
        if name == self.CLOSED_REPO:
            return self.visible  # type: ignore[return-value]
        return 200, {"full_name": name, "private": False, "visibility": "public"}

    def app(
        self, jwt: str, method: str, path: str, body: Mapping[str, object] | None
    ) -> tuple[int, object]:
        if jwt != "signed-jwt":
            raise AssertionError(jwt)
        if (method, path) == ("GET", "/orgs/Quantum-L9/installation"):
            return 200, {"id": 9}
        if (method, path) != ("POST", "/app/installations/9/access_tokens"):
            raise AssertionError((method, path))
        self.minted.append(body)
        return int(str(self.mint)), {"token": "private-token"}

    def private(
        self, method: str, path: str, body: Mapping[str, object] | None
    ) -> tuple[int, object]:
        base = f"/repos/{self.CLOSED_REPO}"
        workflow = f"{base}/actions/workflows/deep-plan.yml"
        if (method, path) == ("DELETE", "/installation/token"):
            self.revoked.append("private-token")
            return 204, None
        if path == "/installation/repositories":
            return 200, {
                "repositories": [{"id": self.reached, "full_name": self.CLOSED_REPO}]
            }
        if self.raises is not None:
            raise self.raises  # type: ignore[misc]
        if path == f"{base}/contents/{WORKFLOW}":
            encoded = base64.b64encode(str(self.entrypoint).encode()).decode()
            return 200, {"content": encoded}
        if method == "POST":
            if path != f"{workflow}/dispatches":
                raise AssertionError(path)
            assert body is not None
            self.dispatched.append(body)
            return int(str(self.dispatch_status)), None
        if path == base:
            return 200, {"id": self.CLOSED_ID, "default_branch": "main"}
        if path == f"{base}/commits/main":
            date = {"committer": {"date": "2026-11-20T03:00:00Z"}}
            return 200, {"sha": self.head, "commit": date}
        if path == workflow:
            return int(str(self.workflow_status)), {"state": "active"}
        if path.startswith(f"{workflow}/runs?"):
            return 200, {"workflow_runs": self.runs}
        raise AssertionError(path)


class PrivateDispatchTests(unittest.TestCase):
    """AGENTS.md section 114: dispatched as before, named on no output."""

    PROJECTION = nightly.RegistryProjection(
        ("Quantum-L9/l9-ci-core", REPO, _Fleet.CLOSED_REPO), "e" * 40
    )
    BY_ID = (nightly.PrivateEntrypoint(_Fleet.CLOSED_ID, WORKFLOW),)
    BY_NAME = nightly.DeepEntrypoint(
        _Fleet.CLOSED_REPO, WORKFLOW, _Fleet.CLOSED_CONTRACT, "dispatch"
    )

    def command(
        self,
        fleet: _Fleet,
        *,
        argv: tuple[str, ...] = ("apply", "--evaluated-at", "2026-11-20T07:17:00Z"),
        entries: tuple[nightly.DeepEntrypoint, ...] = ENTRIES,
        private: tuple[nightly.PrivateEntrypoint, ...] = BY_ID,
        **env: str,
    ) -> tuple[int, dict[str, object], str]:
        """(exit code, result, everything any public surface received)."""
        printed = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            files = {
                "RUNNER_TEMP": tmp,
                "GITHUB_OUTPUT": f"{tmp}/output",
                "GITHUB_STEP_SUMMARY": f"{tmp}/summary",
            }
            settings = {
                **files,
                "GITHUB_REPOSITORY": "Quantum-L9/l9-ci-core",
                "L9_VISIBILITY_TOKEN": "job",
                apply.SWITCH_ENV: "open",
                apply.DISPATCH_TOKEN_ENV: "app-token",
                apply.APP_ID_ENV: "1",
                apply.APP_KEY_ENV: "key",
                **env,
            }
            planner = apply.planner
            with (
                mock.patch.dict(os.environ, settings, clear=True),
                mock.patch.object(apply, "http_transport", fleet.connect),
                mock.patch.object(apply, "app_jwt", return_value="signed-jwt"),
                mock.patch.object(apply.time, "sleep"),
                mock.patch.object(
                    planner, "load_registry_projection", return_value=self.PROJECTION
                ),
                mock.patch.object(planner, "load_entrypoints", return_value=entries),
                mock.patch.object(
                    planner, "load_private_entrypoints", return_value=private
                ),
                redirect_stdout(printed),
                redirect_stderr(printed),
            ):
                code = apply.main(list(argv))
            written = {
                path.name: path.read_text(encoding="utf-8")
                for path in Path(tmp).iterdir()
            }
        result = json.loads(written.get(apply.APPLY_RESULT_NAME, "{}"))
        surfaces = printed.getvalue() + "".join(written.values())
        for secret in (
            "private-repo",
            _Fleet.CLOSED_CONTRACT,
            "private-token",
            "signed-jwt",
        ):
            self.assertNotIn(secret, surfaces)
        return code, result, surfaces

    def only(self, result: Mapping[str, object]) -> Mapping[str, object]:
        rows = result["private_rows"]
        assert isinstance(rows, list)
        [row] = rows
        assert isinstance(row, dict)
        return row

    def test_a_private_entry_is_dispatched_and_never_named(self) -> None:
        # A changed head: the last success was on another commit.
        stale = {
            **success(OLD),
            "display_title": f"deep apply 2026-11-19 {_Fleet.CLOSED_CONTRACT} k0",
        }
        fleet = _Fleet(runs=[stale])
        code, result, _ = self.command(fleet)
        self.assertEqual(0, code)
        self.assertEqual(
            {
                "repository_id": _Fleet.CLOSED_ID,
                "verdict": "DISPATCHED",
                "reason": "code_push",
                "dispatched": True,
                "alert": False,
            },
            self.only(result),
        )
        # Exactly the request a named entry gets (test_changed_repository_...).
        self.assertEqual(
            [
                {
                    "ref": "main",
                    "inputs": {
                        "expected_sha": HEAD,
                        "utc_slot": SLOT,
                        "deep_contract": _Fleet.CLOSED_CONTRACT,
                        "dispatch_key": nightly.dispatch_key(
                            repository_id=_Fleet.CLOSED_ID,
                            slot=SLOT,
                            workflow=WORKFLOW,
                            contract=_Fleet.CLOSED_CONTRACT,
                        ),
                        "mode": "apply",
                    },
                }
            ],
            fleet.dispatched,
        )
        # The public repository still goes through the workflow's own token.
        self.assertEqual("DISPATCHED", only_row(result)["verdict"])
        self.assertEqual(REPO, only_row(result)["repository"])
        self.assertEqual(2, result["dispatch_count"])
        # One repository, by id, with what the workflow's token step asks for.
        self.assertEqual(
            [
                {
                    "repository_ids": [_Fleet.CLOSED_ID],
                    "permissions": {"actions": "write", "contents": "read"},
                }
            ],
            fleet.minted,
        )
        self.assertEqual(["private-token"], fleet.revoked)

    def test_a_tested_private_head_is_not_dispatched_again(self) -> None:
        tested = {
            **success(HEAD),
            "display_title": f"deep apply 2026-11-19 {_Fleet.CLOSED_CONTRACT} k0",
        }
        fleet = _Fleet(runs=[tested])
        code, result, _ = self.command(fleet)
        self.assertEqual(0, code)
        self.assertEqual("SKIPPED_ALREADY_TESTED", self.only(result)["verdict"])
        self.assertEqual([], fleet.dispatched)

    def test_a_named_entry_that_is_not_public_runs_unnamed_and_fails_the_run(
        self,
    ) -> None:
        for visible in (
            (404, None),
            (200, {"full_name": _Fleet.CLOSED_REPO, "private": True}),
            (0, None),
        ):
            with self.subTest(visible=visible):
                fleet = _Fleet(visible=visible)
                code, result, _ = self.command(
                    fleet, entries=(*ENTRIES, self.BY_NAME), private=()
                )
                self.assertEqual(1, code)
                row = self.only(result)
                self.assertEqual("DISPATCHED", row["verdict"])
                self.assertEqual(_Fleet.CLOSED_ID, row["repository_id"])
                self.assertEqual("by_name_not_proven_public", row["declared"])
                self.assertEqual(1, len(fleet.dispatched))
                self.assertEqual(["private-repo"], fleet.minted[0]["repositories"])  # type: ignore[index]

    def test_every_failure_is_an_alert_without_a_name(self) -> None:
        named = RuntimeError(f"cannot read {_Fleet.CLOSED_REPO}")
        cases: dict[str, tuple[dict[str, object], str, str]] = {
            "mint": ({"mint": 422}, "UNKNOWN_PERMISSION", "token_mint:422"),
            "other id": ({"reached": 7}, "UNKNOWN_PERMISSION", "another_repository"),
            "no contract": (
                {"entrypoint": "name: x\n"},
                "UNKNOWN_PERMISSION",
                "entrypoint_states_0_contracts",
            ),
            "two contracts": (
                {"entrypoint": "a-deep/v1 b-deep/v1"},
                "UNKNOWN_PERMISSION",
                "entrypoint_states_2_contracts",
            ),
            "missing workflow": (
                {"workflow_status": 404},
                "UNKNOWN_PERMISSION",
                "permission_denied",
            ),
            "refused": (
                {"dispatch_status": 403},
                "DISPATCH_REFUSED",
                "dispatch_status:403",
            ),
            "raised": ({"raises": named}, "UNKNOWN_PERMISSION", "failed:RuntimeError"),
        }
        for name, (options, verdict, reason) in cases.items():
            with self.subTest(case=name):
                fleet = _Fleet(**options)
                code, result, _ = self.command(fleet)
                row = self.only(result)
                self.assertEqual((verdict, reason), (row["verdict"], row["reason"]))
                self.assertIs(False, row["dispatched"])
                self.assertIs(True, row["alert"])
                self.assertEqual(1, code)
                # The rest of the fleet is unaffected.
                self.assertEqual(1, result["dispatch_count"])
                self.assertEqual(0 if name == "mint" else 1, len(fleet.revoked))

    def test_a_private_entry_outside_the_projection_is_an_alert(self) -> None:
        fleet = _Fleet()
        with mock.patch.object(self, "PROJECTION", PROJECTION):
            code, result, _ = self.command(fleet)
        row = self.only(result)
        self.assertEqual("SKIPPED_NOT_PROJECTED", row["verdict"])
        self.assertEqual((True, 1), (row["alert"], code))
        self.assertEqual([], fleet.dispatched)

    def test_no_app_credential_dispatches_no_private_entry(self) -> None:
        fleet = _Fleet()
        code, result, _ = self.command(fleet, **{apply.APP_KEY_ENV: ""})
        self.assertEqual(1, code)
        self.assertEqual("dispatch_credential_absent", self.only(result)["reason"])
        self.assertEqual([], fleet.minted)

    def test_a_closed_switch_reads_nothing(self) -> None:
        fleet = _Fleet()
        code, result, _ = self.command(fleet, **{apply.SWITCH_ENV: "closed"})
        self.assertEqual(1, code)
        self.assertNotIn("private_rows", result)
        self.assertEqual(([], []), (fleet.minted, fleet.public.calls))

    def test_the_token_action_is_given_only_proven_public_names(self) -> None:
        code, _, surfaces = self.command(
            _Fleet(), argv=("scope",), entries=(*ENTRIES, self.BY_NAME)
        )
        self.assertEqual(0, code)
        self.assertIn("repositories=alpha\n", surfaces)
        self.assertIn("1 of 2 named entry points are proven public", surfaces)
        # An empty list would mint a token for the App's whole installation.
        code, _, surfaces = self.command(
            _Fleet(), argv=("scope",), entries=(self.BY_NAME,)
        )
        self.assertEqual(1, code)
        self.assertNotIn("repositories=", surfaces)

    def test_the_plan_names_only_proven_public_members(self) -> None:
        """A private member seeded in the registry receipt reaches no output."""
        members = list(self.PROJECTION.members)
        digest = hashlib.sha256(("\n".join(members) + "\n").encode()).hexdigest()
        receipt = json.loads(nightly.REGISTRY_PROJECTION.read_text(encoding="utf-8"))
        receipt.update(members=members, members_sha256=digest)
        entries = (*ENTRIES, self.BY_NAME)
        printed = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "receipt.json"
            fixture.write_text(json.dumps(receipt), encoding="utf-8")
            projection = nightly.load_registry_projection(fixture)
            self.assertIn(_Fleet.CLOSED_REPO, projection.members)
            output, summary = Path(tmp) / "plan.json", Path(tmp) / "summary"
            settings = {
                "GITHUB_REPOSITORY": "Quantum-L9/l9-ci-core",
                "GITHUB_STEP_SUMMARY": str(summary),
                "L9_VISIBILITY_TOKEN": "job",
            }
            with (
                mock.patch.dict(os.environ, settings, clear=True),
                mock.patch.object(apply, "http_transport", _Fleet().connect),
                mock.patch.object(
                    nightly, "load_registry_projection", return_value=projection
                ),
                mock.patch.object(nightly, "load_entrypoints", return_value=entries),
                redirect_stdout(printed),
                redirect_stderr(printed),
            ):
                argv = ["plan", "--mode", "plan", "--live", "--evaluated-at"]
                argv += ["2026-11-20T07:17:00Z", "--output"]
                self.assertEqual(0, nightly.main([*argv, str(output)]))
            plan = json.loads(output.read_text(encoding="utf-8"))
            surfaces = printed.getvalue() + summary.read_text(encoding="utf-8")
        for name in ("private-repo", _Fleet.CLOSED_CONTRACT):
            self.assertNotIn(name, surfaces + json.dumps(plan))
        # What the plan decides for everyone else is unchanged.
        whole = nightly.plan_from_projection(
            projection, entries, evaluated_at=EVALUATED, event="schedule", mode="plan"
        )
        rows = whole["rows"]
        assert isinstance(rows, list)
        kept = [row for row in rows if row["repository"] != _Fleet.CLOSED_REPO]
        self.assertEqual(kept, plan["rows"])
        self.assertEqual(
            ["SKIPPED_SELF_SCHEDULED", "SKIPPED_APPLY_CLOSED"],
            [row["verdict"] for row in kept],
        )
        self.assertEqual(
            {"SKIPPED_APPLY_CLOSED": 1, "SKIPPED_SELF_SCHEDULED": 1}, plan["counts"]
        )
        self.assertEqual(1, plan["withheld_count"])

    def test_the_jwt_verifies_under_the_apps_public_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            key, public, signature = (Path(tmp) / name for name in ("k", "p", "s"))
            for command in (
                ["openssl", "genrsa", "-out", str(key), "2048"],
                ["openssl", "rsa", "-in", str(key), "-pubout", "-out", str(public)],
            ):
                subprocess.run(command, check=True, capture_output=True)
            pem = key.read_text(encoding="utf-8")
            for text in (pem, pem.replace("\n", "\\n")):
                jwt = apply.app_jwt("12", text, 1000)
                signed, _, tail = jwt.rpartition(".")
                claims = signed.split(".")[1]
                self.assertEqual(
                    {"iat": 940, "exp": 1540, "iss": "12"},
                    json.loads(base64.urlsafe_b64decode(claims + "==")),
                )
                signature.write_bytes(base64.urlsafe_b64decode(tail + "=="))
                subprocess.run(
                    ["openssl", "dgst", "-sha256", "-verify", str(public)]
                    + ["-signature", str(signature)],
                    input=signed.encode(),
                    check=True,
                    capture_output=True,
                )
        with self.assertRaisesRegex(apply.PrivateReadError, "^app_key_unusable$"):
            apply.app_jwt("12", "not a key", 1000)

    def test_malformed_private_entries_are_refused(self) -> None:
        good = {"repository_id": 5, "workflow": WORKFLOW}
        cases: dict[str, object] = {
            "not a list": {"a": 1},
            "not an object": ["x"],
            "a name": [dict(good, repository="Quantum-L9/private-repo")],
            "a contract": [dict(good, contract=_Fleet.CLOSED_CONTRACT)],
            "no workflow": [{"repository_id": 5}],
            "bad workflow": [dict(good, workflow="ci/deep.yml")],
            "text id": [dict(good, repository_id="5")],
            "boolean id": [dict(good, repository_id=True)],
            "zero id": [dict(good, repository_id=0)],
            "duplicate": [good, good],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "e.json"
            for name, entries in cases.items():
                body = {
                    "schema": nightly.ENTRYPOINTS_SCHEMA,
                    "entrypoints": [],
                    "private_entrypoints": entries,
                }
                path.write_text(json.dumps(body), encoding="utf-8")
                with (
                    self.subTest(name=name),
                    self.assertRaises(nightly.FixtureError) as caught,
                ):
                    nightly.load_private_entrypoints(path)
                self.assertNotIn("private-repo", str(caught.exception))


class PlannerCommandTests(unittest.TestCase):
    """The plan CLI in process, so its live path is measured, not only run."""

    def plan_main(self, argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        out = io.StringIO()
        err = io.StringIO()
        with (
            mock.patch.dict(os.environ, env, clear=True),
            redirect_stdout(out),
            mock.patch.object(sys, "stderr", err),
        ):
            code = nightly.main(argv)
        return code, out.getvalue() + err.getvalue()

    def test_live_plan_writes_output_and_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "plan.json"
            summary = Path(tmp) / "summary"
            code, printed = self.plan_main(
                [
                    "plan",
                    "--mode",
                    "plan",
                    "--live",
                    "--output",
                    str(output),
                    "--evaluated-at",
                    "2026-11-20T16:07:59Z",
                ],
                {"GITHUB_STEP_SUMMARY": str(summary)},
            )
            self.assertEqual(0, code)
            self.assertIn("exit=0", printed)
            plan = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual("projection", plan["registry_status"])
            self.assertIn("not a live schedule receipt", summary.read_text("utf-8"))

    def test_live_plan_without_output_prints_the_plan(self) -> None:
        code, printed = self.plan_main(["plan", "--mode", "plan", "--live"], {})
        self.assertEqual(0, code)
        self.assertIn('"schema": "l9.nightly-plan/v1"', printed)

    def test_fixture_plan_and_flag_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "f.json"
            fixture.write_text(
                json.dumps(
                    {
                        "evaluated_at": "2026-11-19T07:17:00Z",
                        "slot": "2026-11-19",
                        "registry_readable": True,
                        "pagination_complete": True,
                        "repositories": [],
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                0,
                self.plan_main(
                    ["plan", "--mode", "plan", "--fixture", str(fixture)], {}
                )[0],
            )
            cases = {
                "neither": ["plan", "--mode", "plan"],
                "both": ["plan", "--mode", "plan", "--live", "--fixture", str(fixture)],
                "clock": [
                    "plan",
                    "--mode",
                    "plan",
                    "--fixture",
                    str(fixture),
                    "--evaluated-at",
                    "2026-11-19T07:17:00Z",
                ],
                "mode": ["plan", "--mode", "deploy", "--live"],
            }
            for name, argv in cases.items():
                with self.subTest(name=name):
                    self.assertEqual(2, self.plan_main(argv, {})[0])

    def test_paths_outside_the_work_and_temp_directories_are_refused(self) -> None:
        outside = "/proc/self/l9-nightly-plan.json"
        code, printed = self.plan_main(
            ["plan", "--mode", "plan", "--live", "--output", outside], {}
        )
        self.assertEqual(2, code)
        self.assertIn("outside the working and temp directories", printed)
        code, printed = self.plan_main(
            ["plan", "--mode", "plan", "--fixture", "/etc/hostname"], {}
        )
        self.assertEqual(2, code)
        self.assertIn("outside the working and temp directories", printed)

    def test_confined_admits_the_runner_temp_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
                target = Path(tmp) / "plan.json"
                self.assertEqual(target.resolve(), nightly.confined(target))
            with self.assertRaises(nightly.FixtureError):
                nightly.confined(Path(tmp) / ".." / ".." / "etc" / "passwd")

    def test_projection_rejections(self) -> None:
        receipt = json.loads(nightly.REGISTRY_PROJECTION.read_text(encoding="utf-8"))
        repeated = ["Quantum-L9/a", "Quantum-L9/a"]
        digest = (
            __import__("hashlib")
            .sha256(("\n".join(repeated) + "\n").encode())
            .hexdigest()
        )
        cases: dict[str, object] = {
            "schema": dict(receipt, schema="other"),
            "commit": dict(receipt, source={"commit": "main"}),
            "members": dict(receipt, members=[]),
            "repeat": dict(receipt, members=repeated, members_sha256=digest),
            "not_object": ["x"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in cases.items():
                path = Path(tmp) / f"{name}.json"
                path.write_text(json.dumps(body), encoding="utf-8")
                with self.subTest(name=name), self.assertRaises(nightly.FixtureError):
                    nightly.load_registry_projection(path)

    def test_projection_plan_requires_a_utc_clock(self) -> None:
        local = datetime(2026, 11, 20, 7, 17)
        with self.assertRaises(nightly.FixtureError):
            nightly.plan_from_projection(
                PROJECTION, ENTRIES, evaluated_at=local, event="schedule", mode="plan"
            )


if __name__ == "__main__":
    unittest.main()

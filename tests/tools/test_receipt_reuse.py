"""RECEIPT-REUSE (AGENTS.md §76): reuse a pull request's own passing receipt.

``tools/receipt_reuse.py`` decides whether an Analyze job may skip repository
verification because an earlier run of the same pull request already passed
the exact same verification. Every element of the key is read independently;
anything unproven is no reuse with a reason. These tests drive the decision
against an in-memory GitHub and a real git workspace, and hold each refusal.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "receipt_reuse.py"
RECEIPT_TOOL = ROOT / "tools" / "analyze_receipt.py"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


reuse = _load("l9_receipt_reuse", TOOL)
receipt_tool = _load("l9_reuse_analyze_receipt", RECEIPT_TOOL)
scope_tool = _load("l9_reuse_test_scope", ROOT / "tools" / "pr_test_scope.py")

REPO = "Quantum-L9/consumer"
PR = 42
CORE = "c" * 40
MATRIX = "org-semgrep"
IMAGE = ("ubuntu24", "20261214.1.0")
WORKFLOW_ID = 346276019
CURRENT_RUN = 9000
SOURCE_RUN = 8000
#: The clock every R1 and push decision is given, so a fixture's creation time
#: stays inside the age bound whatever day the suite runs (AGENTS.md §82).
NOW = reuse.datetime.datetime(2026, 12, 17, 0, 0, tzinfo=reuse.datetime.timezone.utc)
#: A pull request's scope base, as its payload names it.
SCOPE_BASE = "b" * 40
SCOPED = b'{"action": "scoped"}\n'


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _validate_ok(receipt: Any) -> list[str]:
    return []


class FakeApi:
    """GitHub answers by path; every read is recorded."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.paths: list[str] = []

    def _get(self, path: str) -> Any:
        self.paths.append(path)
        if path not in self.answers:
            raise reuse.ReuseRefused(f"GitHub read failed ({path}): 404")
        return self.answers[path]

    def json(self, path: str) -> Any:
        return self._get(path)

    def read(self, path: str, limit: int = 0) -> bytes:
        value = self._get(path)
        assert isinstance(value, bytes)
        return value


class ReuseCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.workspace = self.tmp / "ws"
        self.workspace.mkdir()
        _git(self.workspace, "init", "-q")
        _git(self.workspace, "config", "user.email", "ci@example.invalid")
        _git(self.workspace, "config", "user.name", "ci")
        (self.workspace / "app.py").write_text("print('ok')\n", encoding="utf-8")
        _git(self.workspace, "add", "app.py")
        _git(self.workspace, "commit", "-q", "-m", "init")
        self.revision = _git(self.workspace, "rev-parse", "HEAD")
        self.tree = _git(self.workspace, "rev-parse", "HEAD^{tree}")
        self.temp = self.tmp / "runner"
        self.temp.mkdir()
        self.event_path = self.tmp / "event.json"
        self.event_path.write_text(
            json.dumps(
                {
                    "pull_request": {
                        "number": PR,
                        "head": {"repo": {"full_name": REPO}},
                    }
                }
            ),
            encoding="utf-8",
        )

    def env(self, **overrides: str) -> dict[str, str]:
        env = {
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_EVENT_PATH": str(self.event_path),
            "GITHUB_RUN_ID": str(CURRENT_RUN),
            "CORE_SHA": CORE,
            "REUSE_MATRIX_ID": MATRIX,
            "ImageOS": IMAGE[0],
            "ImageVersion": IMAGE[1],
            "RUNNER_TEMP": str(self.temp),
        }
        env.update(overrides)
        return env

    # --- a source run, as GitHub would serve it -------------------------------

    def receipt(self, **overrides: Any) -> dict[str, Any]:
        receipt: dict[str, Any] = {
            "schema": "l9.core-analyze-receipt/v4",
            "repository": REPO,
            "run_id": SOURCE_RUN,
            "run_attempt": 1,
            "event": "pull_request",
            "matrix_id": MATRIX,
            "core_sha": CORE,
            "tested_revision": self.revision,
            "verdict": {"result": "pass", "repository_verification": "pass"},
            "raw_report": {
                "phases": {"file": "phases.json", "sha256": self.phases_sha},
                "test_scope": None,
                "expected_tests": None,
            },
        }
        receipt.update(overrides)
        return receipt

    phases = b'{"phases": []}\n'
    phases_sha = hashlib.sha256(phases).hexdigest()

    def key(self, **overrides: Any) -> dict[str, Any]:
        key: dict[str, Any] = {
            "schema": "l9.core-reuse-key/v1",
            "repository": REPO,
            "event": "pull_request",
            "pull_request": PR,
            "tested_revision": self.revision,
            "tree": self.tree,
            "core_sha": CORE,
            "matrix_id": MATRIX,
            "runner_image": f"{IMAGE[0]}/{IMAGE[1]}",
            "reused_from": None,
            "scope_base": None,
        }
        key.update(overrides)
        return key

    def scoped_archive(
        self, key: dict[str, Any] | None = None, scope: bytes = SCOPED
    ) -> bytes:
        """A source whose test phase ran a selection: its receipt hash-binds a
        ``test-scope.json`` naming that action."""

        receipt = self.receipt()
        receipt["raw_report"]["test_scope"] = {
            "file": "test-scope.json",
            "sha256": hashlib.sha256(scope).hexdigest(),
        }
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("l9-core-analyze-receipt.json", json.dumps(receipt))
            archive.writestr("l9-core-reuse-key.json", json.dumps(key or self.key()))
            archive.writestr("phases.json", self.phases.decode())
            archive.writestr("test-scope.json", scope.decode())
        return buffer.getvalue()

    def scope_payload(self, base: str | None = SCOPE_BASE) -> None:
        """This job's pull request payload, naming its scope base."""

        pull: dict[str, Any] = {"number": PR, "head": {"repo": {"full_name": REPO}}}
        if base is not None:
            pull["base"] = {"sha": base}
        self.event_path.write_text(json.dumps({"pull_request": pull}), encoding="utf-8")

    def archive(
        self,
        receipt: dict[str, Any] | None = None,
        key: dict[str, Any] | None = None,
        *,
        phases: bytes | None = None,
        omit: str = "",
    ) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            members = {
                "l9-core-analyze-receipt.json": json.dumps(receipt or self.receipt()),
                "l9-core-reuse-key.json": json.dumps(key or self.key()),
                "phases.json": (phases if phases is not None else self.phases).decode(),
            }
            for name, text in members.items():
                if name != omit:
                    archive.writestr(name, text)
        return buffer.getvalue()

    def run_entry(self, **overrides: Any) -> dict[str, Any]:
        run: dict[str, Any] = {
            "id": SOURCE_RUN,
            "run_attempt": 1,
            "workflow_id": WORKFLOW_ID,
            "event": "pull_request",
            "conclusion": "success",
            "created_at": "2026-12-16T10:00:00Z",
            "head_repository": {"full_name": REPO},
            "pull_requests": [{"number": PR}],
        }
        run.update(overrides)
        return run

    def api(
        self,
        *,
        runs: list[dict[str, Any]] | None = None,
        archive: bytes | None = None,
        tree: str | None = None,
        artifact_name: str | None = None,
        expired: bool = False,
    ) -> FakeApi:
        runs = [self.run_entry()] if runs is None else runs
        answers: dict[str, Any] = {
            f"repos/{REPO}/actions/runs/{CURRENT_RUN}": {"workflow_id": WORKFLOW_ID},
            f"repos/{REPO}/actions/runs?event=pull_request&status=success&per_page=100": {
                "workflow_runs": [self.run_entry(id=CURRENT_RUN), *runs]
            },
            f"repos/{REPO}/git/commits/{self.revision}": {
                "tree": {"sha": tree or self.tree}
            },
        }
        for run in runs:
            name = artifact_name or (
                f"l9-core-analyze-receipt-{run['id']}-{run['run_attempt']}-{MATRIX}"
            )
            answers[f"repos/{REPO}/actions/runs/{run['id']}/artifacts?per_page=100"] = {
                "artifacts": [{"id": 77, "name": name, "expired": expired}]
            }
        answers[f"repos/{REPO}/actions/artifacts/77/zip"] = (
            archive if archive is not None else self.archive()
        )
        return FakeApi(answers)

    def decide(self, api: FakeApi | None, **env: str) -> dict[str, Any]:
        return reuse.decide(
            self.env(**env), self.workspace, api, lambda: _validate_ok, now=NOW
        )


class ReuseDecisionTests(ReuseCase):
    def test_an_exact_earlier_pass_is_reused(self) -> None:
        decision = self.decide(self.api())
        self.assertTrue(decision["reused"], decision)
        self.assertEqual(SOURCE_RUN, decision["source_run_id"])
        receipt_bytes = json.dumps(self.receipt()).encode()
        self.assertEqual(
            hashlib.sha256(receipt_bytes).hexdigest(),
            decision["source_receipt_sha256"],
        )

    def test_a_changed_tree_is_never_reused(self) -> None:
        # GitHub's git database says the source revision has another tree.
        decision = self.decide(self.api(tree="e" * 40))
        self.assertFalse(decision["reused"])
        self.assertIn("does not have this job's tree", decision["refused"][0]["reason"])

    def test_a_key_that_names_another_tree_is_refused(self) -> None:
        archive = self.archive(key=self.key(tree="e" * 40))
        decision = self.decide(self.api(archive=archive))
        self.assertFalse(decision["reused"])
        self.assertIn("reuse key tree", decision["refused"][0]["reason"])

    def test_every_key_element_must_match(self) -> None:
        cases = {
            "another Core": {"CORE_SHA": "a" * 40},
            "another matrix leg": {"REUSE_MATRIX_ID": "other"},
            "another runner image": {"ImageVersion": "20270101.1.0"},
        }
        for what, env in cases.items():
            with self.subTest(case=what):
                decision = self.decide(self.api(), **env)
                self.assertFalse(decision["reused"], decision)

    def test_a_failed_or_skipped_verification_is_never_a_source(self) -> None:
        cases = {
            "verdict incomplete": {"verdict": {"result": "incomplete",
                                               "repository_verification": "pass"}},
            "verification not run": {"verdict": {"result": "pass",
                                                 "repository_verification": "class:not_applicable"}},
        }  # fmt: skip
        for what, overrides in cases.items():
            with self.subTest(case=what):
                archive = self.archive(receipt=self.receipt(**overrides))
                decision = self.decide(self.api(archive=archive))
                self.assertFalse(decision["reused"], decision)

    def test_a_run_that_reused_evidence_is_never_a_source(self) -> None:
        archive = self.archive(key=self.key(reused_from={"run_id": 1}))
        decision = self.decide(self.api(archive=archive))
        self.assertFalse(decision["reused"])
        self.assertIn("never a source", decision["refused"][0]["reason"])

    def test_a_tampered_raw_report_is_refused(self) -> None:
        archive = self.archive(phases=b'{"phases": ["forged"]}\n')
        decision = self.decide(self.api(archive=archive))
        self.assertFalse(decision["reused"])
        self.assertIn(
            "does not match its recorded sha256", decision["refused"][0]["reason"]
        )

    def test_an_invalid_receipt_is_refused(self) -> None:
        decision = reuse.decide(
            self.env(),
            self.workspace,
            self.api(),
            lambda: lambda r: ["bad shape"],
            now=NOW,
        )
        self.assertFalse(decision["reused"])
        self.assertIn("the receipt is invalid", decision["refused"][0]["reason"])

    def test_a_missing_key_or_receipt_is_refused(self) -> None:
        for member in ("l9-core-reuse-key.json", "l9-core-analyze-receipt.json"):
            with self.subTest(member=member):
                decision = self.decide(self.api(archive=self.archive(omit=member)))
                self.assertFalse(decision["reused"])

    def test_an_expired_or_unnamed_artifact_is_refused(self) -> None:
        for api in (self.api(expired=True), self.api(artifact_name="other")):
            with self.subTest():
                self.assertFalse(self.decide(api)["reused"])

    def test_only_this_workflows_successful_runs_of_this_pull_request(self) -> None:
        others = [
            self.run_entry(workflow_id=1),
            self.run_entry(conclusion="failure"),
            self.run_entry(event="push"),
            self.run_entry(pull_requests=[{"number": PR + 1}]),
            self.run_entry(head_repository={"full_name": "someone/fork"}),
        ]
        for run in others:
            with self.subTest(run=run):
                decision = self.decide(self.api(runs=[run]))
                self.assertFalse(decision["reused"])
                self.assertEqual(
                    "no successful earlier run of this pull request", decision["reason"]
                )

    def test_a_fork_pull_request_is_never_bound(self) -> None:
        self.event_path.write_text(
            json.dumps(
                {
                    "pull_request": {
                        "number": PR,
                        "head": {"repo": {"full_name": "x/fork"}},
                    }
                }
            ),
            encoding="utf-8",
        )
        api = self.api()
        decision = self.decide(api)
        self.assertFalse(decision["reused"])
        self.assertEqual([], api.paths, "no GitHub read for an unbound job")

    def test_events_other_than_a_pull_request_never_reuse(self) -> None:
        # A merge group's payload binds it (MergeGroupTests); this pull request
        # payload names no merge group.
        for event in ("merge_group", "push", "schedule", "workflow_dispatch"):
            with self.subTest(event=event):
                decision = self.decide(self.api(), GITHUB_EVENT_NAME=event)
                self.assertFalse(decision["reused"])

    def test_an_unknown_element_is_no_reuse_without_a_read(self) -> None:
        for env in ({"ImageOS": ""}, {"CORE_SHA": "main"}, {"REUSE_MATRIX_ID": ""}):
            with self.subTest(env=env):
                api = self.api()
                self.assertFalse(self.decide(api, **env)["reused"])
                self.assertEqual([], api.paths)

    def test_no_token_or_an_unreadable_github_is_no_reuse(self) -> None:
        self.assertFalse(self.decide(None)["reused"])
        broken = FakeApi({})
        decision = self.decide(broken)
        self.assertFalse(decision["reused"])
        self.assertIn("GitHub read failed", decision["reason"])

    def test_a_later_valid_source_is_used_when_the_newest_is_refused(self) -> None:
        newest = self.run_entry(id=SOURCE_RUN + 1, created_at="2026-12-16T11:00:00Z")
        api = self.api(runs=[newest, self.run_entry()])
        # The newest run's artifact lists another name; the older one proves it.
        api.answers[
            f"repos/{REPO}/actions/runs/{SOURCE_RUN + 1}/artifacts?per_page=100"
        ] = {"artifacts": []}
        decision = self.decide(api)
        self.assertTrue(decision["reused"], decision)
        self.assertEqual(SOURCE_RUN, decision["source_run_id"])
        self.assertEqual(SOURCE_RUN + 1, decision["refused"][0]["run_id"])


#: The record Core writes when it leaves the test phase to the nightly
#: (docs/test-phase-nightly.md): a receipt that is ``incomplete`` for that alone.
NIGHTLY_SCOPE = b'{"action": "nightly", "whole_suite": "nightly"}\n'
OBLIGATIONS = (
    "revision_bound",
    "scope_recorded",
    "expected_derived",
    "collection_complete",
    "tests_passed",
)


def deferred_obligations(declared: str = "test") -> dict[str, str]:
    """The obligation statuses Core itself records for a run that left its test
    phase to the nightly. Never written out by hand: an invented set once passed
    here while every real receipt was refused."""

    phases = [
        {"phase": name, "status": "pass", "counts": {"status": "unknown"}}
        for name in ("setup", "check")
    ]
    completeness, _ = receipt_tool.completeness_for(
        receipt_tool.CompletenessInput(
            workspace=ROOT,
            tested="d" * 40,
            phases=phases,
            scope={"action": "nightly"},
            action="nightly",
            report=ROOT,
            out=ROOT,
            roots=["tests/**"],
            test_phase=declared,
        )
    )
    rows = receipt_tool.obligations_for(
        "d" * 40, {"action": "nightly"}, completeness, "success", phases, declared
    )
    return {row["id"]: row["status"] for row in rows}


class DeferredCase(ReuseCase):
    """A source whose pull request ran setup, validate and check only."""

    def deferred_archive(
        self,
        *,
        scope: bytes = NIGHTLY_SCOPE,
        action: str = "nightly",
        verification: str = "pass",
        base: str | None = SCOPE_BASE,
        tree: str | None = None,
        detail: str = "",
        phases: list[dict[str, Any]] | None = None,
        **status: str,
    ) -> bytes:
        states = {**deferred_obligations(), **status}
        receipt = self.receipt(
            verdict={"result": "incomplete", "repository_verification": verification},
            selected_suite={"action": action},
            obligations=[
                {"id": k, "status": v, "detail": detail} for k, v in states.items()
            ],
        )
        if phases is not None:
            receipt["phases"] = phases
        receipt["raw_report"]["test_scope"] = {
            "file": "test-scope.json",
            "sha256": hashlib.sha256(scope).hexdigest(),
        }
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("l9-core-analyze-receipt.json", json.dumps(receipt))
            archive.writestr(
                "l9-core-reuse-key.json",
                json.dumps(self.key(scope_base=base, tree=tree or self.tree)),
            )
            archive.writestr("phases.json", self.phases.decode())
            archive.writestr("test-scope.json", scope.decode())
        return buffer.getvalue()


class DeferredTestPhaseTests(DeferredCase):
    """A re-run of an unchanged pull request reuses a run that left only its
    test phase to the nightly (AGENTS.md §99)."""

    def setUp(self) -> None:
        super().setUp()
        self.scope_payload()

    def test_the_deferred_test_phase_alone_does_not_block_reuse(self) -> None:
        decision = self.decide(self.api(archive=self.deferred_archive()))
        self.assertTrue(decision["reused"], decision)

    #: What a stopped test phase leaves: listed, because it began, and not passed.
    BEGAN = [
        {"phase": "setup", "status": "pass"},
        {"phase": "test-fast", "status": "not_run"},
    ]

    def test_a_stopped_test_phase_is_no_source_and_no_delta_base(self) -> None:
        for tree in (None, "e" * 40):
            with self.subTest(tree=tree):
                archive = self.deferred_archive(phases=self.BEGAN, tree=tree)
                decision = self.decide(
                    self.api(archive=archive, tree=tree or self.tree)
                )
                self.assertFalse(decision["reused"], decision)
                self.assertIsNone(decision["delta"], decision)
                self.assertIn("verdict is not pass", decision["refused"][0]["reason"])

    def test_only_a_run_whose_tests_ran_is_said_to_have_passed(self) -> None:
        full = self.archive(key=self.key(scope_base=SCOPE_BASE))
        for archive, passed in ((full, True), (self.deferred_archive(), False)):
            with self.subTest(passed=passed):
                decision = self.decide(self.api(archive=archive))
                self.assertTrue(decision["reused"], decision)
                with contextlib.redirect_stdout(io.StringIO()) as printed:
                    reuse._write_outputs({}, decision)
                said = reuse.reuse_statement(not passed)
                self.assertIn(f"statement={said}\n", printed.getvalue())
                self.assertEqual(passed, "passed" in said)
                self.assertEqual(passed, "passed" in decision["reason"])
                self.assertEqual(not passed, "without its tests" in said)
        none = self.decide(None)
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            reuse._write_outputs({}, none)
        self.assertIn("statement=\n", printed.getvalue())

    def test_the_withheld_wording_is_the_receipts_own(self) -> None:
        self.assertTrue(
            receipt_tool.EXTERNAL_WITHHELD.startswith(reuse.EXTERNAL_WITHHELD)
        )

    def test_any_other_open_obligation_is_refused(self) -> None:
        cases: list[dict[str, Any]] = [
            {name: state}
            for name in ("revision_bound", "scope_recorded")
            for state in ("unknown", "unsatisfied")
        ]
        cases += [{name: "unsatisfied"} for name in reuse.TEST_OBLIGATIONS]
        cases += [
            {"action": "full"},
            {"verification": "fail"},
            # AGENTS.md section 111: a withheld checkout is a second gap.
            {"detail": receipt_tool.EXTERNAL_WITHHELD},
        ]
        for case in cases:
            with self.subTest(case=case):
                archive = self.deferred_archive(**case)
                decision = self.decide(self.api(archive=archive))
                self.assertFalse(decision["reused"], decision)
                self.assertIsNone(decision["delta"], decision)

    def test_it_is_never_a_delta_base(self) -> None:
        # Its tests never ran, so a later push may not be narrowed to the change
        # since it. The same source with its tests run is one.
        tree = "e" * 40
        deferred = self.deferred_archive(tree=tree)
        full = self.archive(key=self.key(tree=tree, scope_base=SCOPE_BASE))
        for archive, offered in ((deferred, False), (full, True)):
            with self.subTest(offered=offered):
                decision = self.decide(self.api(archive=archive, tree=tree))
                self.assertFalse(decision["reused"], decision)
                self.assertEqual(offered, decision["delta"] is not None, decision)

    def test_a_malformed_obligation_list_is_refused(self) -> None:
        suite = {"action": "nightly"}
        real = [{"id": k, "status": v} for k, v in deferred_obligations().items()]
        good, open_tests = real[:-1], real[-1]
        self.assertEqual("tests_passed", open_tests["id"])
        for rows in (
            None,
            [],
            ["x"],
            good,
            [open_tests],
            [*good, open_tests, open_tests],
        ):
            with self.subTest(rows=rows):
                receipt = {"selected_suite": suite, "obligations": rows}
                self.assertFalse(reuse._only_tests_deferred(receipt))
        self.assertTrue(
            reuse._only_tests_deferred(
                {"selected_suite": suite, "obligations": [*good, open_tests]}
            )
        )

    def test_the_receipts_core_really_writes_are_recognised(self) -> None:
        # ``.github`` declares ``validate``; most repositories declare ``test``.
        for declared in ("test", "validate"):
            with self.subTest(declared=declared):
                states = deferred_obligations(declared)
                self.assertEqual(set(OBLIGATIONS), set(states))
                rows = [{"id": k, "status": v} for k, v in states.items()]
                receipt = {
                    "selected_suite": {"action": "nightly"},
                    "obligations": rows,
                }
                self.assertTrue(reuse._only_tests_deferred(receipt), states)

    def test_another_or_unknown_base_is_refused(self) -> None:
        for base in ("e" * 40, None):
            with self.subTest(base=base):
                archive = self.deferred_archive(base=base)
                decision = self.decide(self.api(archive=archive))
                self.assertFalse(decision["reused"], decision)
                self.assertIn("another base", decision["refused"][0]["reason"])


class MergeGroupTests(DeferredCase):
    """A merge group reuses its pull request's run only when that run did
    everything the group would do (AGENTS.md §99)."""

    def setUp(self) -> None:
        super().setUp()
        self.queue()

    def queue(self, number: int = PR, **overrides: Any) -> None:
        group: dict[str, Any] = {
            "head_ref": f"refs/heads/gh-readonly-queue/main/pr-{number}-{SCOPE_BASE}",
            "base_ref": "refs/heads/main",
            "base_sha": SCOPE_BASE,
        }
        group.update(overrides)
        self.event_path.write_text(json.dumps({"merge_group": group}), encoding="utf-8")

    def group(self, api: FakeApi, **env: str) -> dict[str, Any]:
        return self.decide(api, GITHUB_EVENT_NAME="merge_group", **env)

    def test_the_identical_tree_on_the_same_base_is_reused(self) -> None:
        full = self.archive(key=self.key(scope_base=SCOPE_BASE))
        for what, archive in (("deferred", self.deferred_archive()), ("full", full)):
            with self.subTest(source=what):
                decision = self.group(self.api(archive=archive))
                self.assertTrue(decision["reused"], decision)
                self.assertEqual(SOURCE_RUN, decision["source_run_id"])

    def test_a_stopped_pull_request_run_proves_no_merge_group(self) -> None:
        began = DeferredTestPhaseTests.BEGAN
        decision = self.group(self.api(archive=self.deferred_archive(phases=began)))
        self.assertFalse(decision["reused"], decision)

    def test_a_queue_ref_that_does_not_name_one_pull_request_is_refused(self) -> None:
        queue = "refs/heads/gh-readonly-queue"
        cases: list[dict[str, Any]] = [
            {"head_ref": None},
            {"head_ref": "refs/heads/main"},
            {"head_ref": f"{queue}/main/pr-0-{SCOPE_BASE}"},
            {"head_ref": f"{queue}/main/pr-{PR}-{SCOPE_BASE[:12]}"},
            {"head_ref": f"{queue}/main/pr-{PR}-{SCOPE_BASE}/x"},
            {"base_ref": "refs/heads/release"},
            {"base_ref": None},
            {"base_sha": "e" * 40},
            {"base_sha": None},
        ]
        for case in cases:
            with self.subTest(case=case):
                self.queue(**case)
                api = self.api(archive=self.deferred_archive())
                self.assertFalse(self.group(api)["reused"])
                self.assertEqual([], api.paths, "no GitHub read for an unbound job")

    def test_a_target_branch_with_slashes_is_read_whole(self) -> None:
        self.queue(
            head_ref=(f"refs/heads/gh-readonly-queue/release/v1/pr-{PR}-{SCOPE_BASE}"),
            base_ref="refs/heads/release/v1",
        )
        self.assertTrue(self.group(self.api(archive=self.deferred_archive()))["reused"])

    def test_another_pull_requests_run_is_never_a_source(self) -> None:
        self.queue(number=PR + 1)
        decision = self.group(self.api(archive=self.deferred_archive()))
        self.assertFalse(decision["reused"])
        self.assertEqual(
            "no successful earlier run of this pull request", decision["reason"]
        )

    def test_a_fork_is_never_a_source(self) -> None:
        run = self.run_entry(head_repository={"full_name": "someone/fork"})
        api = self.api(runs=[run], archive=self.deferred_archive())
        self.assertFalse(self.group(api)["reused"])

    def test_another_tree_runs_in_full_and_offers_no_delta(self) -> None:
        # Another pull request ahead in the queue, or a base that moved.
        archive = self.archive(key=self.key(tree="e" * 40, scope_base=SCOPE_BASE))
        decision = self.group(self.api(archive=archive, tree="e" * 40))
        self.assertFalse(decision["reused"], decision)
        self.assertIsNone(decision["delta"], decision)

    def test_a_narrowed_source_is_refused(self) -> None:
        for scope in (
            b'{"action": "scoped"}\n',
            b'{"action": "none"}\n',
            b'{"action": "full", "whole_suite": "nightly"}\n',
        ):
            with self.subTest(scope=scope):
                archive = self.scoped_archive(self.key(scope_base=SCOPE_BASE), scope)
                decision = self.group(self.api(archive=archive))
                self.assertFalse(decision["reused"], decision)
                self.assertIn("proves no merge group", decision["refused"][0]["reason"])

    def test_another_or_unknown_base_is_refused(self) -> None:
        for base in ("e" * 40, None):
            for what, archive in (
                ("deferred", self.deferred_archive(base=base)),
                ("full", self.archive(key=self.key(scope_base=base))),
            ):
                with self.subTest(base=base, source=what):
                    decision = self.group(self.api(archive=archive))
                    self.assertFalse(decision["reused"], decision)
                    self.assertIn("another base", decision["refused"][0]["reason"])

    def test_every_other_bound_still_holds(self) -> None:
        archive = self.deferred_archive()
        for env in (
            {"CORE_SHA": "a" * 40},
            {"REUSE_MATRIX_ID": "other"},
            {"ImageVersion": "20270101.1.0"},
        ):
            with self.subTest(env=env):
                self.assertFalse(self.group(self.api(archive=archive), **env)["reused"])
        old = self.run_entry(created_at="2026-12-09T00:00:00Z")
        self.assertFalse(self.group(self.api(runs=[old], archive=archive))["reused"])
        chained = self.key(scope_base=SCOPE_BASE, reused_from={"run_id": 1})
        self.assertFalse(
            self.group(self.api(archive=self.archive(key=chained)))["reused"]
        )


PUSH_CORE = "a" * 40
PR_HEAD = "d" * 40
CORE_TREE = "9" * 40


class SourceAgeTests(ReuseCase):
    """AGENTS.md §82: a source run older than seven days proves nothing here.
    Reuse never lifts the organization's evidence age limit."""

    ZIP = f"repos/{REPO}/actions/artifacts/77/zip"

    def test_a_stale_or_undated_source_is_refused_before_its_artifact_is_read(
        self,
    ) -> None:
        cases = {
            "one second past seven days": "2026-12-09T23:59:59Z",
            "a month old": "2026-11-17T00:00:00Z",
            "no creation time": None,
            "an unreadable creation time": "yesterday",
            "a creation time with no zone": "2026-12-16T10:00:00",
        }
        for what, created in cases.items():
            with self.subTest(case=what):
                api = self.api(runs=[self.run_entry(created_at=created)])
                decision = self.decide(api)
                self.assertFalse(decision["reused"], decision)
                self.assertEqual(
                    [SOURCE_RUN], [item["run_id"] for item in decision["refused"]]
                )
                self.assertIn("younger than 7 days", decision["refused"][0]["reason"])
                self.assertNotIn(self.ZIP, api.paths, "a stale source is not read")

    def test_a_source_exactly_seven_days_old_is_still_reused(self) -> None:
        api = self.api(runs=[self.run_entry(created_at="2026-12-10T00:00:00Z")])
        self.assertTrue(self.decide(api)["reused"])

    def test_a_stale_pass_on_another_tree_is_no_delta_base(self) -> None:
        api = self.api(runs=[self.run_entry(created_at="2026-12-01T00:00:00Z")])
        (self.workspace / "other.py").write_text("x = 1\n", encoding="utf-8")
        _git(self.workspace, "add", "other.py")
        _git(self.workspace, "commit", "-q", "-m", "a new head")
        decision = self.decide(api)
        self.assertFalse(decision["reused"], decision)
        self.assertIsNone(decision["delta"], "stale evidence narrows nothing")

    def test_a_dated_source_is_used_when_an_undated_one_is_refused(self) -> None:
        # An undated run sorts first and is refused by age; the dated, fresh
        # run after it is still read and reused.
        undated = self.run_entry(id=SOURCE_RUN + 1, created_at=None)
        api = self.api(runs=[self.run_entry()])
        listing = (
            f"repos/{REPO}/actions/runs?event=pull_request&status=success&per_page=100"
        )
        api.answers[listing]["workflow_runs"].append(undated)
        decision = self.decide(api)
        self.assertTrue(decision["reused"], decision)
        self.assertEqual(SOURCE_RUN, decision["source_run_id"])
        self.assertEqual(
            [SOURCE_RUN + 1], [item["run_id"] for item in decision["refused"]]
        )

    def test_the_bound_is_the_nightly_bound(self) -> None:
        self.assertEqual(7, reuse.MAX_SOURCE_AGE_DAYS)
        self.assertEqual(reuse.MAX_SOURCE_AGE_DAYS, reuse.NIGHTLY_MAX_AGE_DAYS)


class ScopeTests(ReuseCase):
    """AGENTS.md §82: a narrower qualification never satisfies a stronger one.
    A source whose test phase ran a selection proves a pull request only from
    the same scope base; a source that ran the whole suite proves any."""

    def setUp(self) -> None:
        super().setUp()
        self.scope_payload()

    def test_a_scoped_source_from_the_same_scope_base_is_reused(self) -> None:
        api = self.api(archive=self.scoped_archive(self.key(scope_base=SCOPE_BASE)))
        decision = self.decide(api)
        self.assertTrue(decision["reused"], decision)
        self.assertEqual(SCOPE_BASE, decision["key"]["scope_base"])

    def test_a_skipped_test_phase_counts_as_scoped(self) -> None:
        archive = self.scoped_archive(self.key(), scope=b'{"action": "none"}\n')
        decision = self.decide(self.api(archive=archive))
        self.assertFalse(decision["reused"], decision)

    def test_a_scoped_source_from_another_or_unknown_base_is_refused(self) -> None:
        cases = {
            "another base": "d" * 40,
            "no base in the key": None,
            "a branch name, not a revision": "main",
            "a short revision": SCOPE_BASE[:12],
        }
        for what, base in cases.items():
            with self.subTest(case=what):
                api = self.api(archive=self.scoped_archive(self.key(scope_base=base)))
                decision = self.decide(api)
                self.assertFalse(decision["reused"], decision)
                self.assertIn("another scope base", decision["refused"][0]["reason"])

    def test_a_job_with_no_known_scope_base_refuses_a_scoped_source(self) -> None:
        self.scope_payload(base=None)
        decision = self.decide(self.api(archive=self.scoped_archive()))
        self.assertFalse(decision["reused"], decision)
        self.assertIsNone(decision["key"]["scope_base"])
        self.assertIn("another scope base", decision["refused"][0]["reason"])

    def test_a_full_source_is_reused_whatever_base_its_key_names(self) -> None:
        for base in (SCOPE_BASE, "d" * 40, None):
            with self.subTest(base=base):
                api = self.api(archive=self.archive(key=self.key(scope_base=base)))
                self.assertTrue(self.decide(api)["reused"])

    def test_a_scoped_source_on_another_tree_is_still_the_delta_base(self) -> None:
        # R2 is not narrowed: its delta diffs two whole trees, so the base a
        # scoped source diffed from does not enter it (AGENTS.md §77).
        api = self.api(archive=self.scoped_archive(self.key(scope_base="d" * 40)))
        (self.workspace / "other.py").write_text("x = 1\n", encoding="utf-8")
        _git(self.workspace, "add", "other.py")
        _git(self.workspace, "commit", "-q", "-m", "a new head")
        decision = self.decide(api)
        self.assertFalse(decision["reused"], decision)
        self.assertEqual(SOURCE_RUN, decision["delta"]["source_run_id"])

    def test_verify_source_holds_the_same_rule(self) -> None:
        key, _reason = reuse.current_key(self.env(), self.workspace)
        api = self.api(archive=self.scoped_archive(self.key(scope_base="d" * 40)))
        run = self.run_entry()
        with self.assertRaisesRegex(reuse.ReuseRefused, "another scope base"):
            reuse.verify_source(api, run, key, _validate_ok)

    def test_the_key_beside_the_receipt_records_the_scope_base(self) -> None:
        out = self.temp / "l9-analyze-receipt"
        out.mkdir()
        self.assertEqual(
            0, reuse.cmd_key(self.env(RECEIPT_WORKSPACE=str(self.workspace)))
        )
        key = json.loads((out / "l9-core-reuse-key.json").read_text())
        self.assertEqual(SCOPE_BASE, key["scope_base"])

    def test_a_push_key_records_no_scope_base(self) -> None:
        out = self.temp / "l9-analyze-receipt"
        out.mkdir()
        env = self.env(RECEIPT_WORKSPACE=str(self.workspace), GITHUB_EVENT_NAME="push")
        self.assertEqual(0, reuse.cmd_key(env))
        key = json.loads((out / "l9-core-reuse-key.json").read_text())
        self.assertIsNone(key["scope_base"])


class PushTests(ReuseCase):
    """RECEIPT-REUSE push (AGENTS.md §78): Core's own default-branch push
    reuses the merged pull request's run on the identical tree."""

    def setUp(self) -> None:
        super().setUp()
        self.push_payload()

    def push_payload(self, **overrides: Any) -> None:
        payload: dict[str, Any] = {
            "ref": "refs/heads/main",
            "after": self.revision,
            "repository": {"default_branch": "main"},
        }
        payload.update(overrides)
        self.event_path.write_text(json.dumps(payload), encoding="utf-8")

    def push_env(self, **overrides: str) -> dict[str, str]:
        env = {
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_SHA": self.revision,
            "REUSE_INPUT_EVENT": "push",
            "CORE_SHA": PUSH_CORE,
        }
        env.update(overrides)
        return env

    def pull(self, **overrides: Any) -> dict[str, Any]:
        pull: dict[str, Any] = {
            "number": PR,
            "merged_at": "2026-12-17T10:00:00Z",
            "merge_commit_sha": self.revision,
            "base": {"repo": {"full_name": REPO}},
            "head": {"sha": PR_HEAD, "repo": {"full_name": REPO}},
        }
        pull.update(overrides)
        return pull

    def push_api(
        self, *, pulls: list[dict[str, Any]] | None = None, core_tree: str = CORE_TREE
    ) -> FakeApi:
        source = self.run_entry(path=".github/workflows/org-ci.yml", head_sha=PR_HEAD)
        api = self.api(runs=[source])
        runs = api.answers.pop(
            f"repos/{REPO}/actions/runs?event=pull_request&status=success&per_page=100"
        )
        runs["workflow_runs"] = [source]
        api.answers[
            f"repos/{REPO}/actions/runs?event=pull_request&status=success"
            f"&per_page=100&head_sha={PR_HEAD}"
        ] = runs
        api.answers[f"repos/{REPO}/commits/{self.revision}/pulls"] = (
            [self.pull()] if pulls is None else pulls
        )
        api.answers[f"repos/{REPO}/git/commits/{PUSH_CORE}"] = {
            "tree": {"sha": CORE_TREE}
        }
        api.answers[f"repos/{REPO}/git/commits/{CORE}"] = {"tree": {"sha": core_tree}}
        return api

    def test_a_push_reuses_its_merged_pull_requests_run(self) -> None:
        decision = self.decide(self.push_api(), **self.push_env())
        self.assertTrue(decision["reused"], decision)
        self.assertEqual(SOURCE_RUN, decision["source_run_id"])
        self.assertEqual(PR, decision["key"]["pull_request"])
        self.assertEqual(CORE_TREE, decision["key"]["core_tree"])

    def test_a_merged_pull_requests_run_as_github_serves_it_is_refused(self) -> None:
        # AGENTS.md §78, note of 2026-12-22: GitHub empties a run's
        # pull_requests once the pull request is merged, so a real push finds
        # no source. The case above lists it, which GitHub never does here.
        api = self.push_api()
        listing = (
            f"repos/{REPO}/actions/runs?event=pull_request&status=success"
            f"&per_page=100&head_sha={PR_HEAD}"
        )
        api.answers[listing]["workflow_runs"][0]["pull_requests"] = []
        decision = self.decide(api, **self.push_env())
        self.assertFalse(decision["reused"], decision)
        self.assertEqual(PR, decision["key"]["pull_request"])
        self.assertEqual(
            "no successful earlier run of this pull request", decision["reason"]
        )
        self.assertEqual([], decision["refused"])

    def test_an_incomplete_source_receipt_never_satisfies_a_push(self) -> None:
        # The second refusal of the same note: a pull request runs no test
        # phase (§85), so its receipt's verdict is incomplete.
        api = self.push_api()
        api.answers[f"repos/{REPO}/actions/artifacts/77/zip"] = self.archive(
            self.receipt(
                verdict={"result": "incomplete", "repository_verification": "pass"}
            )
        )
        decision = self.decide(api, **self.push_env())
        self.assertFalse(decision["reused"], decision)
        self.assertIn("verdict is not pass", decision["refused"][0]["reason"])

    def test_a_push_is_refused_without_one_merged_pull_request(self) -> None:
        cases = {
            "none": [],
            "two": [self.pull(), self.pull(number=PR + 1)],
            "not merged": [self.pull(merged_at=None)],
            "another merge commit": [self.pull(merge_commit_sha="e" * 40)],
            "a fork head": [self.pull(head={"sha": PR_HEAD, "repo": {"full_name": "x/y"}})],
        }  # fmt: skip
        for what, pulls in cases.items():
            with self.subTest(case=what):
                decision = self.decide(self.push_api(pulls=pulls), **self.push_env())
                self.assertFalse(decision["reused"], decision)

    def test_a_push_off_the_default_branch_or_caller_is_never_reused(self) -> None:
        cases = {
            "another branch": ({"ref": "refs/heads/feature"}, {}),
            "no default branch": ({"repository": {}}, {}),
            "not the push caller": ({}, {"REUSE_INPUT_EVENT": ""}),
            "GITHUB_SHA is not the pushed revision": ({}, {"GITHUB_SHA": "e" * 40}),
        }  # fmt: skip
        for what, (payload, env) in cases.items():
            with self.subTest(case=what):
                self.push_payload(**payload)
                api = self.push_api()
                decision = self.decide(api, **self.push_env(**env))
                self.assertFalse(decision["reused"], decision)
                self.assertEqual([], api.paths, "no GitHub read before admission")
        self.push_payload()

    def test_a_scoped_source_never_satisfies_a_push(self) -> None:
        # AGENTS.md §82: a push is never scoped and owes the whole suite. The
        # merged pull request's run proves it only if that run was full, even
        # when its key names a scope base.
        for scope in (SCOPED, b'{"action": "none"}\n'):
            with self.subTest(scope=scope):
                api = self.push_api()
                api.answers[f"repos/{REPO}/actions/artifacts/77/zip"] = (
                    self.scoped_archive(self.key(scope_base=SCOPE_BASE), scope=scope)
                )
                decision = self.decide(api, **self.push_env())
                self.assertFalse(decision["reused"], decision)
                self.assertIn(
                    "a scoped test phase; it proves no push",
                    decision["refused"][0]["reason"],
                )

    def test_a_shadow_source_ran_the_whole_suite_and_is_reused(self) -> None:
        # Shadow records what "on" would do and runs everything: action full.
        api = self.push_api()
        api.answers[f"repos/{REPO}/actions/artifacts/77/zip"] = self.scoped_archive(
            scope=b'{"action": "full", "shadow_action": "scoped"}\n'
        )
        self.assertTrue(self.decide(api, **self.push_env())["reused"])

    def test_a_stale_source_never_satisfies_a_push(self) -> None:
        api = self.push_api()
        listing = (
            f"repos/{REPO}/actions/runs?event=pull_request&status=success"
            f"&per_page=100&head_sha={PR_HEAD}"
        )
        api.answers[listing]["workflow_runs"][0]["created_at"] = "2026-12-01T00:00:00Z"
        decision = self.decide(api, **self.push_env())
        self.assertFalse(decision["reused"], decision)
        self.assertIn("younger than 7 days", decision["refused"][0]["reason"])

    def test_a_source_on_another_core_tree_is_refused(self) -> None:
        decision = self.decide(self.push_api(core_tree="8" * 40), **self.push_env())
        self.assertFalse(decision["reused"], decision)
        self.assertIn("another Core tree", decision["refused"][0]["reason"])

    def test_a_changed_tree_is_never_reused_on_a_push(self) -> None:
        api = self.push_api()
        api.answers[f"repos/{REPO}/git/commits/{self.revision}"] = {
            "tree": {"sha": "e" * 40}
        }
        decision = self.decide(api, **self.push_env())
        self.assertFalse(decision["reused"], decision)

    def test_pull_request_keys_still_compare_core_sha(self) -> None:
        decision = self.decide(self.api(), CORE_SHA=PUSH_CORE)
        self.assertFalse(decision["reused"], decision)


class DeltaTests(ReuseCase):
    """R2: a proven pass on another tree of this pull request is the delta
    base. It is offered, never reused, and only when every other element of
    the key matches."""

    def advance(self) -> tuple[str, str]:
        """Move this job past the source's tree; return the source's revision
        and tree. The source run passed the earlier commit."""

        prev, prev_tree = self.revision, self.tree
        (self.workspace / "other.py").write_text("x = 1\n", encoding="utf-8")
        _git(self.workspace, "add", "other.py")
        _git(self.workspace, "commit", "-q", "-m", "main moved")
        return prev, prev_tree

    def test_a_pass_on_another_tree_is_offered_as_the_delta(self) -> None:
        api = self.api()  # the source passed the first commit
        prev, prev_tree = self.advance()
        decision = self.decide(api)
        self.assertFalse(decision["reused"], decision)
        self.assertEqual(
            {
                "source_run_id": SOURCE_RUN,
                "source_receipt_sha256": hashlib.sha256(
                    json.dumps(self.receipt()).encode()
                ).hexdigest(),
                "prev_revision": prev,
                "prev_tree": prev_tree,
            },
            decision["delta"],
        )

    def test_an_exact_match_wins_over_a_delta(self) -> None:
        older = self.run_entry()
        api = self.api(runs=[older])
        prev, prev_tree = self.advance()
        newer_revision = _git(self.workspace, "rev-parse", "HEAD")
        newer_tree = _git(self.workspace, "rev-parse", "HEAD^{tree}")
        newest = self.run_entry(id=SOURCE_RUN + 1, created_at="2026-12-16T11:00:00Z")
        name = f"l9-core-analyze-receipt-{SOURCE_RUN + 1}-1-{MATRIX}"
        api.answers[
            f"repos/{REPO}/actions/runs/{SOURCE_RUN + 1}/artifacts?per_page=100"
        ] = {"artifacts": [{"id": 78, "name": name, "expired": False}]}
        self.revision, self.tree = newer_revision, newer_tree
        api.answers[f"repos/{REPO}/actions/artifacts/78/zip"] = self.archive(
            receipt=self.receipt(run_id=SOURCE_RUN + 1)
        )
        api.answers[f"repos/{REPO}/git/commits/{newer_revision}"] = {
            "tree": {"sha": newer_tree}
        }
        listing = (
            f"repos/{REPO}/actions/runs?event=pull_request&status=success&per_page=100"
        )
        api.answers[listing]["workflow_runs"].insert(1, newest)
        decision = self.decide(api)
        self.assertTrue(decision["reused"], decision)
        self.assertEqual(SOURCE_RUN + 1, decision["source_run_id"])
        self.assertIsNone(decision["delta"])
        self.assertNotEqual(prev_tree, newer_tree)
        self.assertTrue(prev)

    def test_a_source_refused_for_anything_else_is_no_delta(self) -> None:
        cases = {
            "it reused evidence itself": {"archive": {"key": {"reused_from": {"run_id": 1}}}},
            "another Core": {"env": {"CORE_SHA": "a" * 40}},
            "another runner image": {"env": {"ImageVersion": "20270101.1.0"}},
            "GitHub records another tree": {"tree": "e" * 40},
        }  # fmt: skip
        for what, case in cases.items():
            with self.subTest(case=what):
                archive = None
                if "archive" in case:
                    archive = self.archive(key=self.key(**case["archive"]["key"]))
                api = self.api(archive=archive, tree=case.get("tree"))
                decision = self.decide(api, **case.get("env", {}))
                self.assertFalse(decision["reused"], decision)
                self.assertIsNone(decision["delta"], decision)

    def test_the_outputs_name_the_delta_revision(self) -> None:
        output = self.tmp / "output"
        decision = {"reused": False, "reason": "r", "source_run_id": None,
                    "source_receipt_sha256": None,
                    "delta": {"prev_revision": "a" * 40}}  # fmt: skip
        reuse._write_outputs({"GITHUB_OUTPUT": str(output)}, decision)
        lines = dict(
            line.split("=", 1)
            for line in output.read_text(encoding="utf-8").splitlines()
        )
        self.assertEqual("a" * 40, lines["delta-revision"])

    def test_a_job_that_used_the_delta_is_never_a_source(self) -> None:
        out = self.temp / "l9-analyze-receipt"
        out.mkdir()
        env = self.env(RECEIPT_WORKSPACE=str(self.workspace))
        (self.temp / "l9-receipt-reuse.json").write_text(
            json.dumps({"reused": False, "delta": {"source_run_id": SOURCE_RUN}}),
            encoding="utf-8",
        )
        # Offered but not used: the key stays a source.
        reuse.cmd_key(env)
        key = json.loads((out / "l9-core-reuse-key.json").read_text())
        self.assertIsNone(key["reused_from"])
        (self.temp / reuse.DELTA_USED_FILE).write_text(
            json.dumps({"source_run_id": SOURCE_RUN,
                        "source_receipt_sha256": "f" * 64}),
            encoding="utf-8",
        )  # fmt: skip
        reuse.cmd_key(env)
        key = json.loads((out / "l9-core-reuse-key.json").read_text())
        self.assertEqual(
            {"run_id": SOURCE_RUN, "receipt_sha256": "f" * 64, "rule": "delta_scope"},
            key["reused_from"],
        )
        (self.temp / reuse.DELTA_USED_FILE).write_text("{bad", encoding="utf-8")
        reuse.cmd_key(env)
        key = json.loads((out / "l9-core-reuse-key.json").read_text())
        self.assertEqual("delta_scope", key["reused_from"]["rule"])


MG_RUN = 7000


class BaseProofTests(ReuseCase):
    """Step 3 (AGENTS.md §79): record whether the scope base was proven passed
    by a protected-ref (merge_group) run. Record only; nothing runs otherwise."""

    def setUp(self) -> None:
        super().setUp()
        self.event_path.write_text(
            json.dumps(
                {
                    "pull_request": {
                        "number": PR,
                        "base": {"sha": self.revision},
                        "head": {"sha": "e" * 40, "repo": {"full_name": REPO}},
                    }
                }
            ),
            encoding="utf-8",
        )

    def mg_receipt(self, **overrides: Any) -> dict[str, Any]:
        return self.receipt(run_id=MG_RUN, event="merge_group", **overrides)

    def mg_key(self, **overrides: Any) -> dict[str, Any]:
        return self.key(event="merge_group", **overrides)

    def proof_api(
        self,
        *,
        archive: bytes | None = None,
        runs: list[dict[str, Any]] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> FakeApi:
        run = {
            "id": MG_RUN,
            "run_attempt": 1,
            "workflow_id": WORKFLOW_ID,
            "event": "merge_group",
            "conclusion": "success",
            "head_sha": self.revision,
            "created_at": "2026-12-16T09:00:00Z",
        }
        answers: dict[str, Any] = {
            f"repos/{REPO}/actions/runs/{CURRENT_RUN}": {"workflow_id": WORKFLOW_ID},
            f"repos/{REPO}/git/commits/{self.revision}": {"tree": {"sha": self.tree}},
            (
                f"repos/{REPO}/actions/runs?event=merge_group&head_sha={self.revision}"
                "&status=success&per_page=100"
            ): {"workflow_runs": [run] if runs is None else runs},
            f"repos/{REPO}/actions/runs/{MG_RUN}/artifacts?per_page=100": {
                "artifacts": [
                    {"id": 78, "name": f"l9-core-analyze-receipt-{MG_RUN}-1-{MATRIX}"}
                ]
            },
            f"repos/{REPO}/actions/artifacts/78/zip": (
                archive
                if archive is not None
                else self.archive(self.mg_receipt(), self.mg_key())
            ),
        }
        answers.update(extra or {})
        return FakeApi(answers)

    def prove(self, api: FakeApi | None, **env: str) -> dict[str, Any]:
        return reuse.prove_base(
            self.env(**env), self.workspace, api, lambda: _validate_ok
        )

    def test_a_full_merge_group_pass_at_the_base_proves_it(self) -> None:
        proof = self.prove(self.proof_api())
        self.assertTrue(proof["proven"], proof)
        self.assertEqual(proof["run_id"], MG_RUN)
        self.assertEqual(proof["revision"], self.revision)
        self.assertEqual(proof["tree"], self.tree)
        self.assertEqual(proof["rule"], "full")
        self.assertRegex(proof["receipt_sha256"], "^[0-9a-f]{64}$")

    def test_a_scoped_proving_run_is_recorded_as_scoped(self) -> None:
        scope = b'{"action": "scoped"}\n'
        receipt = self.mg_receipt()
        receipt["raw_report"]["test_scope"] = {
            "file": "test-scope.json",
            "sha256": hashlib.sha256(scope).hexdigest(),
        }
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("l9-core-analyze-receipt.json", json.dumps(receipt))
            archive.writestr("l9-core-reuse-key.json", json.dumps(self.mg_key()))
            archive.writestr("phases.json", self.phases.decode())
            archive.writestr("test-scope.json", scope.decode())
        proof = self.prove(self.proof_api(archive=buffer.getvalue()))
        self.assertTrue(proof["proven"], proof)
        self.assertEqual(proof["rule"], "scoped")

    def test_a_delta_scoped_proving_run_is_scoped(self) -> None:
        key = self.mg_key(reused_from={"run_id": 1, "rule": "delta_scope"})
        proof = self.prove(self.proof_api(archive=self.archive(self.mg_receipt(), key)))
        self.assertEqual((proof["proven"], proof["rule"]), (True, "scoped"))

    def hop_extra(self, key: dict[str, Any]) -> tuple[dict[str, Any], str]:
        source = self.archive(self.receipt(), key)
        with zipfile.ZipFile(io.BytesIO(source)) as archive:
            digest = hashlib.sha256(
                archive.read("l9-core-analyze-receipt.json")
            ).hexdigest()
        return (
            {
                f"repos/{REPO}/actions/runs/{SOURCE_RUN}": {
                    "id": SOURCE_RUN,
                    "run_attempt": 1,
                },
                f"repos/{REPO}/actions/runs/{SOURCE_RUN}/artifacts?per_page=100": {
                    "artifacts": [
                        {
                            "id": 77,
                            "name": f"l9-core-analyze-receipt-{SOURCE_RUN}-1-{MATRIX}",
                        }
                    ]
                },
                f"repos/{REPO}/actions/artifacts/77/zip": source,
            },
            digest,
        )

    def test_a_proving_run_that_reused_is_followed_one_hop(self) -> None:
        extra, digest = self.hop_extra(self.key())
        key = self.mg_key(reused_from={"run_id": SOURCE_RUN, "receipt_sha256": digest})
        api = self.proof_api(archive=self.archive(self.mg_receipt(), key), extra=extra)
        proof = self.prove(api)
        self.assertEqual((proof["proven"], proof["rule"]), (True, "reused"), proof)

    def test_two_hops_or_a_wrong_digest_are_refused(self) -> None:
        extra, digest = self.hop_extra(
            self.key(reused_from={"run_id": 1, "receipt_sha256": "0" * 64})
        )
        for named in (digest, "0" * 64):
            with self.subTest(digest=named):
                key = self.mg_key(
                    reused_from={"run_id": SOURCE_RUN, "receipt_sha256": named}
                )
                api = self.proof_api(
                    archive=self.archive(self.mg_receipt(), key), extra=extra
                )
                proof = self.prove(api)
                self.assertFalse(proof["proven"])
                self.assertTrue(proof["refused"])

    def test_an_unproven_base_names_why(self) -> None:
        cases = {
            "no run": self.proof_api(runs=[]),
            "failed": self.proof_api(
                archive=self.archive(
                    self.mg_receipt(verdict={"result": "fail"}), self.mg_key()
                )
            ),
            "another tree": self.proof_api(
                archive=self.archive(self.mg_receipt(), self.mg_key(tree="1" * 40))
            ),
            "a pull_request receipt": self.proof_api(
                archive=self.archive(self.receipt(run_id=MG_RUN), self.mg_key())
            ),
            "another workflow": self.proof_api(
                runs=[
                    {
                        "id": MG_RUN,
                        "run_attempt": 1,
                        "workflow_id": 1,
                        "event": "merge_group",
                        "conclusion": "success",
                        "head_sha": self.revision,
                    }
                ]
            ),
        }
        for name, api in cases.items():
            with self.subTest(name):
                proof = self.prove(api)
                self.assertFalse(proof["proven"])
                self.assertTrue(proof["reason"])

    def test_a_corrupt_proving_artifact_is_a_refusal_not_a_crash(self) -> None:
        """A member whose bytes fail the zip CRC raises BadZipFile from
        ZipFile.read; it must record an unproven base, never escape (F-684-4)."""
        raw = bytearray(self.archive(self.mg_receipt(), self.mg_key()))
        with zipfile.ZipFile(io.BytesIO(bytes(raw))) as archive:
            member = archive.read("l9-core-analyze-receipt.json")
        at = bytes(raw).index(member)
        raw[at] ^= 0x01
        with zipfile.ZipFile(io.BytesIO(bytes(raw))) as archive:
            with self.assertRaises(zipfile.BadZipFile):
                archive.read("l9-core-analyze-receipt.json")
        proof = self.prove(self.proof_api(archive=bytes(raw)))
        self.assertFalse(proof["proven"], proof)
        self.assertEqual([MG_RUN], [item["run_id"] for item in proof["refused"]])
        self.assertIn("unreadable", proof["refused"][0]["reason"])

    def test_the_scope_base_follows_run_py(self) -> None:
        base, _ = reuse.scope_base_revision(self.env(), self.workspace)
        self.assertEqual(base, self.revision)
        head = self.revision
        _git(self.workspace, "checkout", "-q", "-b", "side")
        (self.workspace / "b.py").write_text("x = 1\n", encoding="utf-8")
        _git(self.workspace, "add", "b.py")
        _git(self.workspace, "commit", "-q", "-m", "side")
        side = _git(self.workspace, "rev-parse", "HEAD")
        _git(self.workspace, "checkout", "-q", head)
        (self.workspace / "c.py").write_text("y = 1\n", encoding="utf-8")
        _git(self.workspace, "add", "c.py")
        _git(self.workspace, "commit", "-q", "-m", "main")
        first = _git(self.workspace, "rev-parse", "HEAD")
        _git(self.workspace, "merge", "-q", "--no-edit", side)
        self.event_path.write_text(
            json.dumps(
                {
                    "pull_request": {
                        "number": PR,
                        "base": {"sha": head},
                        "head": {"sha": side, "repo": {"full_name": REPO}},
                    }
                }
            ),
            encoding="utf-8",
        )
        base, _ = reuse.scope_base_revision(self.env(), self.workspace)
        self.assertEqual(base, first)
        group = self.tmp / "group.json"
        group.write_text(json.dumps({"merge_group": {"base_sha": "a" * 40}}))
        base, _ = reuse.scope_base_revision(
            self.env(GITHUB_EVENT_NAME="merge_group", GITHUB_EVENT_PATH=str(group)),
            self.workspace,
        )
        self.assertEqual(base, "a" * 40)

    def test_a_push_or_no_token_reads_nothing(self) -> None:
        api = self.proof_api()
        self.assertFalse(self.prove(api, GITHUB_EVENT_NAME="push")["proven"])
        self.assertEqual(api.paths, [])
        self.assertEqual(self.prove(None)["reason"], "no GitHub token for this step")


CORE_REPO = "Quantum-L9/l9-ci-core"
NIGHTLY_MATRIX = "nightly-full-suite-quantum-l9-consumer"
NIGHTLY_RUN = 6000
NIGHTLY_CORE_TREE = "7" * 40
REGISTRY_SHA = "e" * 40
REGISTRY_INPUT = "ref:Quantum-L9/.github@refs/heads/main"
REGISTRY_PATH = "repos/Quantum-L9/.github/git/ref/heads/main"
#: The drift of the fixture consumer: no dependency manifest, no scanner.
NIGHTLY_DRIFT = {"inputs": {REGISTRY_INPUT: REGISTRY_SHA, "dependencies": "locked"}}


class NightlyCase(ReuseCase):
    """Fixtures for a nightly-full-suite leg (AGENTS.md §80)."""

    NOW = reuse.datetime.datetime(
        2026, 12, 18, 6, 0, tzinfo=reuse.datetime.timezone.utc
    )

    def nenv(self, **overrides: str) -> dict[str, str]:
        env = self.env(
            GITHUB_REPOSITORY=CORE_REPO,
            GITHUB_EVENT_NAME="schedule",
            RECEIPT_REPOSITORY=REPO,
            RECEIPT_REVISION=self.revision,
            REUSE_MATRIX_ID=NIGHTLY_MATRIX,
            REUSE_LEG_CLASS="test",
            REUSE_DRIFT_INPUTS="{}",
            REUSE_FORCE_FULL="false",
        )
        env.update(overrides)
        return env

    def nreceipt(self, **overrides: Any) -> dict[str, Any]:
        return self.receipt(
            run_id=NIGHTLY_RUN, event="schedule", matrix_id=NIGHTLY_MATRIX, **overrides
        )

    def nkey(self, **overrides: Any) -> dict[str, Any]:
        fields: dict[str, Any] = {"drift": NIGHTLY_DRIFT}
        fields.update(overrides)
        return self.key(
            event="schedule", pull_request=None, matrix_id=NIGHTLY_MATRIX, **fields
        )

    def napi(
        self,
        *,
        archive: bytes | None = None,
        run: dict[str, Any] | None = None,
        source_core_tree: str = NIGHTLY_CORE_TREE,
        registry_sha: str | None = REGISTRY_SHA,
    ) -> FakeApi:
        entry = {
            "id": NIGHTLY_RUN,
            "run_attempt": 1,
            "event": "schedule",
            "path": ".github/workflows/nightly-full-suite.yml",
            "created_at": "2026-12-17T06:00:00Z",
            # What GitHub records for the run (F-685-2): Core's default
            # branch, at the Core revision the leg's receipt names.
            "head_branch": "main",
            "head_sha": CORE,
        }
        entry.update(run or {})
        registry = (
            {REGISTRY_PATH: {"object": {"sha": registry_sha}}} if registry_sha else {}
        )
        return FakeApi(
            {
                **registry,
                f"repos/{CORE_REPO}": {"default_branch": "main"},
                f"repos/{CORE_REPO}/git/commits/{CORE}": {
                    "tree": {"sha": NIGHTLY_CORE_TREE}
                },
                f"repos/{CORE_REPO}/git/commits/{'d' * 40}": {
                    "tree": {"sha": source_core_tree}
                },
                (
                    f"repos/{CORE_REPO}/actions/workflows/nightly-full-suite.yml/runs"
                    "?status=completed&per_page=100"
                ): {"workflow_runs": [entry]},
                f"repos/{CORE_REPO}/actions/runs/{NIGHTLY_RUN}/artifacts?per_page=100": {
                    "artifacts": [
                        {
                            "id": 79,
                            "name": f"l9-core-analyze-receipt-{NIGHTLY_RUN}-1-{NIGHTLY_MATRIX}",
                        }
                    ]
                },
                f"repos/{CORE_REPO}/actions/artifacts/79/zip": (
                    archive
                    if archive is not None
                    else self.archive(self.nreceipt(), self.nkey())
                ),
            }
        )

    def decide_nightly(self, api: FakeApi | None, **env: str) -> dict[str, Any]:
        return reuse.decide_nightly(
            self.nenv(**env), self.workspace, api, lambda: _validate_ok, now=self.NOW
        )


class NightlyTests(NightlyCase):
    """Step 2 (AGENTS.md §80): a nightly leg reuses a recent nightly pass of
    the same consumer revision on the same Core tree; never a reused leg."""

    def test_a_scoped_source_leg_is_refused(self) -> None:
        # AGENTS.md §82: a nightly leg owes the whole suite.
        receipt = self.nreceipt()
        receipt["raw_report"]["test_scope"] = {
            "file": "test-scope.json",
            "sha256": hashlib.sha256(SCOPED).hexdigest(),
        }
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("l9-core-analyze-receipt.json", json.dumps(receipt))
            archive.writestr("l9-core-reuse-key.json", json.dumps(self.nkey()))
            archive.writestr("phases.json", self.phases.decode())
            archive.writestr("test-scope.json", SCOPED.decode())
        decision = self.decide_nightly(self.napi(archive=buffer.getvalue()))
        self.assertFalse(decision["reused"], decision)
        self.assertIn("not the whole suite", decision["refused"][0]["reason"])

    def test_a_recent_pass_of_the_same_leg_is_reused(self) -> None:
        decision = self.decide_nightly(self.napi())
        self.assertTrue(decision["reused"], decision)
        self.assertEqual(decision["source_run_id"], NIGHTLY_RUN)
        self.assertEqual(decision["rule"], "nightly_same_tree")
        self.assertEqual(decision["key"]["repository"], REPO)

    def test_another_core_revision_with_the_same_tree_is_reused(self) -> None:
        archive = self.archive(
            self.nreceipt(core_sha="d" * 40), self.nkey(core_sha="d" * 40)
        )
        self.assertTrue(
            self.decide_nightly(self.napi(archive=archive, run={"head_sha": "d" * 40}))[
                "reused"
            ]
        )

    def test_a_run_on_another_branch_is_never_a_source(self) -> None:
        # F-685-2: a workflow_dispatch on any branch runs the same path and
        # can write a receipt naming main's revision. Only a run GitHub records
        # on Core's default branch is a source.
        for branch in ("attacker/branch", "", None):
            with self.subTest(branch=branch):
                api = self.napi(
                    run={"event": "workflow_dispatch", "head_branch": branch}
                )
                decision = self.decide_nightly(api)
                self.assertFalse(decision["reused"], decision)
                self.assertNotIn(
                    f"repos/{CORE_REPO}/actions/artifacts/79/zip", api.paths
                )

    def own_night(
        self, called: list[dict[str, str]] | None, **env: str
    ) -> dict[str, Any]:
        """The decision in a repository's own night (AGENTS.md §113): its runs of the
        calling workflow hold the receipts, Core holds Core's trees."""
        own = ".github/workflows/l9-nightly.yml"
        api = self.napi(
            run={"head_sha": "e" * 40, "path": own, "referenced_workflows": called}
        )
        api.answers = {
            path.replace(
                f"repos/{CORE_REPO}/actions/", f"repos/{REPO}/actions/"
            ).replace("nightly-full-suite.yml/runs", "l9-nightly.yml/runs"): body
            for path, body in api.answers.items()
        }
        api.answers[f"repos/{REPO}"] = {"default_branch": "main"}
        env = {"GITHUB_WORKFLOW_REF": f"{REPO}/{own}@refs/heads/main", **env}
        return self.decide_nightly(api, GITHUB_REPOSITORY=REPO, **env)

    CALLED = f"{CORE_REPO}/.github/workflows/self-nightly.yml@{CORE}"

    def test_a_repositorys_own_night_reuses_its_own_pass(self) -> None:
        nested = self.CALLED.replace("self-nightly", "nightly-full-suite")
        decision = self.own_night(
            [{"path": self.CALLED, "sha": CORE}, {"path": nested, "sha": CORE}]
        )
        self.assertTrue(decision["reused"], decision)
        self.assertEqual(NIGHTLY_RUN, decision["source_run_id"])

    def test_an_own_run_proves_nothing_unless_it_called_that_core(self) -> None:
        other = {"path": self.CALLED, "sha": "e" * 40}
        for called in (
            None,
            [],
            [other],
            [{"path": self.CALLED.replace(CORE_REPO, "x/l9-ci-core"), "sha": CORE}],
            [{"path": self.CALLED.replace("self-nightly", "org-ci"), "sha": CORE}],
            [{"path": self.CALLED, "sha": CORE}, other],
        ):
            with self.subTest(called=called):
                decision = self.own_night(called)
                self.assertFalse(decision["reused"])
                self.assertIn("recorded head", decision["refused"][0]["reason"])

    def test_an_own_run_whose_workflow_is_unknown_is_not_reused(self) -> None:
        for ref in ("", "x/y/.github/workflows/l9-nightly.yml@refs/heads/main"):
            with self.subTest(ref=ref):
                decision = self.own_night(None, GITHUB_WORKFLOW_REF=ref)
                self.assertFalse(decision["reused"])
                self.assertIn("own workflow is unknown", decision["reason"])

    def test_the_receipts_core_revision_must_be_the_runs_recorded_head(self) -> None:
        # The receipt names CORE; GitHub says the run ran another revision.
        decision = self.decide_nightly(self.napi(run={"head_sha": "e" * 40}))
        self.assertFalse(decision["reused"], decision)
        self.assertIn("not the run's recorded head", decision["refused"][0]["reason"])

    def test_an_unreadable_default_branch_is_no_reuse(self) -> None:
        api = self.napi()
        del api.answers[f"repos/{CORE_REPO}"]
        decision = self.decide_nightly(api)
        self.assertFalse(decision["reused"], decision)

    def test_each_differing_element_runs_the_leg(self) -> None:
        cases = {
            "core tree": self.napi(
                archive=self.archive(
                    self.nreceipt(core_sha="d" * 40), self.nkey(core_sha="d" * 40)
                ),
                source_core_tree="8" * 40,
            ),
            "revision": self.napi(
                archive=self.archive(
                    self.nreceipt(tested_revision="1" * 40), self.nkey()
                )
            ),
            "tree": self.napi(
                archive=self.archive(self.nreceipt(), self.nkey(tree="1" * 40))
            ),
            "image": self.napi(
                archive=self.archive(self.nreceipt(), self.nkey(runner_image="other/1"))
            ),
            "consumer": self.napi(
                archive=self.archive(
                    self.nreceipt(repository="Quantum-L9/other"), self.nkey()
                )
            ),
            "failed": self.napi(
                archive=self.archive(
                    self.nreceipt(verdict={"result": "fail"}), self.nkey()
                )
            ),
            "reused leg": self.napi(
                archive=self.archive(
                    self.nreceipt(),
                    self.nkey(reused_from={"run_id": 1, "rule": "nightly_same_tree"}),
                )
            ),
            "old": self.napi(run={"created_at": "2026-12-10T06:00:00Z"}),
            "another workflow": self.napi(run={"path": ".github/workflows/org-ci.yml"}),
            "a push run": self.napi(run={"event": "push"}),
        }
        for name, api in cases.items():
            with self.subTest(name):
                decision = self.decide_nightly(api)
                self.assertFalse(decision["reused"], decision)
                self.assertTrue(decision["reason"])

    def test_a_wrong_checkout_or_event_reads_nothing(self) -> None:
        for env in (
            {"RECEIPT_REVISION": "1" * 40},
            {"GITHUB_EVENT_NAME": "pull_request"},
            {"REUSE_MATRIX_ID": ""},
        ):
            with self.subTest(env=env):
                api = self.napi()
                self.assertFalse(self.decide_nightly(api, **env)["reused"])
                self.assertEqual(api.paths, [])
        self.assertEqual(
            self.decide_nightly(None)["reason"], "no GitHub token for this step"
        )

    def test_a_skipped_leg_records_its_source_and_the_consumer(self) -> None:
        decision = self.decide_nightly(self.napi())
        (self.temp / reuse.DECISION_FILE).write_text(json.dumps(decision))
        key = reuse.build_key(self.nenv(RECEIPT_WORKSPACE=str(self.workspace)))
        self.assertEqual(key["repository"], REPO)
        self.assertEqual(
            key["reused_from"],
            {
                "run_id": NIGHTLY_RUN,
                "receipt_sha256": decision["source_receipt_sha256"],
                "rule": "nightly_same_tree",
            },
        )


class NightlySkipSafeTests(NightlyCase):
    """NIGHTLY-SKIP-SAFE (AGENTS.md §81, docs/receipt-reuse.md §80): a security
    leg never skips, unknown or changed drift runs the leg, and force_full
    disables every skip. Each case below would reuse but for its one guard."""

    def commit(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.workspace / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        _git(self.workspace, "add", *files)
        _git(self.workspace, "commit", "-q", "-m", "files")
        self.revision = _git(self.workspace, "rev-parse", "HEAD")
        self.tree = _git(self.workspace, "rev-parse", "HEAD^{tree}")

    def test_requirements_that_reach_outside_the_file_are_not_locked(self) -> None:
        # F-689-1: an option line brings in requirements this file does not pin.
        pinned = "a==1 --hash=sha256:" + "0" * 64
        self.assertTrue(reuse._requirements_locked(pinned + "\n"))
        self.assertTrue(reuse._requirements_locked("--require-hashes\n" + pinned))
        for line in (
            "-r reqs/base.txt",
            "-c constraints.txt",
            "-e .",
            "--index-url https://x",
        ):
            with self.subTest(line=line):
                self.assertFalse(reuse._requirements_locked(line + "\n"))
                self.assertFalse(reuse._requirements_locked(pinned + "\n" + line))
        self.assertFalse(reuse._requirements_locked("a==1\n"))

    def test_unpinned_resolution_outside_the_root_file_runs_the_leg(self) -> None:
        # F-689-1: each of these was skip-eligible with dependencies "locked".
        pinned = "a==1 --hash=sha256:" + "0" * 64 + "\n"
        for name, files, word in (
            (
                "include",
                {"requirements.txt": "-r reqs/base.txt\n", "reqs/base.txt": "a\n"},
                "requirements.txt",
            ),
            (
                "editable",
                {"requirements.txt": "-e .\n", "setup.py": "x\n", "uv.lock": "x\n"},
                "requirements.txt",
            ),
            (
                "setup_py_only",
                {"setup.py": "from setuptools import setup\n"},
                "setup.py has no lockfile",
            ),
            (
                "setup_cfg_only",
                {"setup.cfg": "[metadata]\n"},
                "setup.cfg has no lockfile",
            ),
            (
                "subdirectory",
                {"requirements.txt": pinned, "svc/requirements-dev.txt": "b>=2\n"},
                "svc/requirements-dev.txt",
            ),
        ):
            with self.subTest(case=name):
                self.commit(files)
                decision = self.decide_nightly(self.napi())
                self.assertFalse(decision["reused"], decision)
                self.assertIsNone(decision["drift"])
                self.assertTrue(
                    any(word in item for item in decision["drift_unknown"]),
                    decision["drift_unknown"],
                )
                _git(self.workspace, "rm", "-q", "-r", "--", *files)
                _git(self.workspace, "commit", "-q", "-m", "reset")
                self.revision = _git(self.workspace, "rev-parse", "HEAD")

    def test_the_baseline_still_reuses(self) -> None:
        decision = self.decide_nightly(self.napi())
        self.assertTrue(decision["reused"], decision)
        self.assertEqual(decision["drift"], NIGHTLY_DRIFT)
        self.assertEqual(decision["key"]["drift"], NIGHTLY_DRIFT)
        self.assertFalse(decision["force_full"])
        self.assertEqual(decision["leg_class"], "test")

    def test_a_build_leg_may_reuse(self) -> None:
        self.assertTrue(
            self.decide_nightly(self.napi(), REUSE_LEG_CLASS="build")["reused"]
        )

    def test_a_security_leg_never_skips(self) -> None:
        for leg_class in sorted(reuse.NIGHTLY_SECURITY_CLASSES):
            with self.subTest(leg_class=leg_class):
                api = self.napi()
                decision = self.decide_nightly(api, REUSE_LEG_CLASS=leg_class)
                self.assertFalse(decision["reused"], decision)
                self.assertEqual(decision["reason"], f"a {leg_class} leg never skips")
                # Refused before any earlier run is read.
                self.assertNotIn(
                    f"repos/{CORE_REPO}/actions/workflows/nightly-full-suite.yml/runs"
                    "?status=completed&per_page=100",
                    api.paths,
                )

    def test_a_scanner_matrix_id_never_skips_whatever_its_class(self) -> None:
        for matrix_id in (
            "nightly-codeql-quantum-l9-consumer",
            "nightly-pip-audit",
            "nightly-gitleaks",
            "nightly-sbom",
            "org-semgrep",
        ):
            with self.subTest(matrix_id=matrix_id):
                decision = self.decide_nightly(self.napi(), REUSE_MATRIX_ID=matrix_id)
                self.assertFalse(decision["reused"], decision)
                self.assertIn("security leg", decision["reason"])

    def test_an_unknown_or_missing_class_never_skips(self) -> None:
        for leg_class in ("", "lint", "unknown"):
            with self.subTest(leg_class=leg_class):
                decision = self.decide_nightly(self.napi(), REUSE_LEG_CLASS=leg_class)
                self.assertFalse(decision["reused"], decision)
                self.assertIn("is not test or build", decision["reason"])

    def test_a_suite_that_runs_a_scanner_never_skips(self) -> None:
        for name, text in (
            ("Makefile", "check:\n\tpip-audit --strict\n"),
            ("ops/make/security.mk", "scan:\n\tgitleaks detect\n"),
            (".pre-commit-config.yaml", "repos:\n  - id: osv-scanner\n"),
            ("package.json", '{"scripts": {"check": "npm audit"}}\n'),
        ):
            with self.subTest(name=name):
                self.commit({name: text})
                if name == "package.json":
                    self.commit({"package-lock.json": "{}\n"})
                archive = self.archive(self.nreceipt(), self.nkey(tree=self.tree))
                decision = self.decide_nightly(self.napi(archive=archive))
                self.assertFalse(decision["reused"], decision)
                self.assertIn(f"{name} runs ", decision["reason"])
                self.assertIsNone(decision["drift"])

    def test_an_unknown_drift_input_prevents_the_skip(self) -> None:
        cases: dict[str, tuple[dict[str, str], FakeApi]] = {
            "unresolved floating reference": ({}, self.napi(registry_sha=None)),
            "malformed reference answer": ({}, self.napi(registry_sha="main")),
            "no declared inputs": ({"REUSE_DRIFT_INPUTS": ""}, self.napi()),
            "inputs not JSON": ({"REUSE_DRIFT_INPUTS": "{"}, self.napi()),
            "inputs not an object": ({"REUSE_DRIFT_INPUTS": "[]"}, self.napi()),
            "unknown scanner digest": (
                {"REUSE_DRIFT_INPUTS": json.dumps({"tool:semgrep": "unknown"})},
                self.napi(),
            ),
            "latest image": (
                {"REUSE_DRIFT_INPUTS": json.dumps({"image:scanner": "latest"})},
                self.napi(),
            ),
            "empty advisory version": (
                {"REUSE_DRIFT_INPUTS": json.dumps({"advisory-db:osv": ""})},
                self.napi(),
            ),
            "unnamed kind": (
                {"REUSE_DRIFT_INPUTS": json.dumps({"semgrep": "sha256:" + "a" * 64})},
                self.napi(),
            ),
        }
        for name, (env, api) in cases.items():
            with self.subTest(name):
                decision = self.decide_nightly(api, **env)
                self.assertFalse(decision["reused"], decision)
                self.assertTrue(
                    decision["reason"].startswith("external drift is unknown"),
                    decision["reason"],
                )
                self.assertIsNone(decision["drift"])
                self.assertTrue(decision["drift_unknown"])

    def test_unlocked_dependencies_prevent_the_skip(self) -> None:
        for files in (
            {"pyproject.toml": "[project]\nname='x'\n"},
            {"package.json": "{}\n"},
            {"requirements.txt": "requests>=2\n"},
            {"requirements-dev.txt": "requests==2.32.3\n"},
        ):
            with self.subTest(files=sorted(files)):
                self.commit(files)
                archive = self.archive(self.nreceipt(), self.nkey(tree=self.tree))
                decision = self.decide_nightly(self.napi(archive=archive))
                self.assertFalse(decision["reused"], decision)
                self.assertIn("external drift is unknown", decision["reason"])

    def test_locked_dependencies_still_reuse(self) -> None:
        self.commit(
            {
                "pyproject.toml": "[project]\nname='x'\n",
                "uv.lock": "version = 1\n",
                "requirements.txt": (
                    "requests==2.32.3 \\\n    --hash=sha256:" + "a" * 64 + "\n"
                ),
            }
        )
        archive = self.archive(self.nreceipt(), self.nkey(tree=self.tree))
        decision = self.decide_nightly(self.napi(archive=archive))
        self.assertTrue(decision["reused"], decision)

    def test_a_changed_scanner_digest_prevents_the_skip(self) -> None:
        declared = {"tool:semgrep": "sha256:" + "a" * 64}
        drift = {"inputs": {**NIGHTLY_DRIFT["inputs"], **declared}}
        archive = self.archive(self.nreceipt(), self.nkey(drift=drift))
        same = self.decide_nightly(
            self.napi(archive=archive), REUSE_DRIFT_INPUTS=json.dumps(declared)
        )
        self.assertTrue(same["reused"], same)
        changed = self.decide_nightly(
            self.napi(archive=archive),
            REUSE_DRIFT_INPUTS=json.dumps({"tool:semgrep": "sha256:" + "b" * 64}),
        )
        self.assertFalse(changed["reused"], changed)
        self.assertIn("drift", changed["refused"][0]["reason"])

    def test_a_changed_advisory_version_or_floating_reference_prevents_the_skip(
        self,
    ) -> None:
        declared = {"advisory-db:osv": "2026-12-17"}
        drift = {"inputs": {**NIGHTLY_DRIFT["inputs"], **declared}}
        archive = self.archive(self.nreceipt(), self.nkey(drift=drift))
        moved_db = self.decide_nightly(
            self.napi(archive=archive),
            REUSE_DRIFT_INPUTS=json.dumps({"advisory-db:osv": "2026-12-18"}),
        )
        self.assertFalse(moved_db["reused"], moved_db)
        moved_ref = self.decide_nightly(
            self.napi(registry_sha="f" * 40),
        )
        self.assertFalse(moved_ref["reused"], moved_ref)

    def test_a_source_key_without_drift_never_matches(self) -> None:
        for drift in (None, {}, {"inputs": {}}):
            with self.subTest(drift=drift):
                archive = self.archive(self.nreceipt(), self.nkey(drift=drift))
                decision = self.decide_nightly(self.napi(archive=archive))
                self.assertFalse(decision["reused"], decision)
        legacy = self.nkey()
        del legacy["drift"]
        decision = self.decide_nightly(
            self.napi(archive=self.archive(self.nreceipt(), legacy))
        )
        self.assertFalse(decision["reused"], decision)

    def test_force_full_disables_every_skip(self) -> None:
        for value in ("true", "TRUE", "1", "yes"):
            with self.subTest(value=value):
                api = self.napi()
                decision = self.decide_nightly(api, REUSE_FORCE_FULL=value)
                self.assertFalse(decision["reused"], decision)
                self.assertTrue(decision["force_full"])
                self.assertEqual(
                    decision["reason"],
                    "force_full: every skip is disabled for this run",
                )
        for value in ("", "false", "False"):
            with self.subTest(value=value):
                self.assertTrue(
                    self.decide_nightly(self.napi(), REUSE_FORCE_FULL=value)["reused"]
                )

    def test_the_key_beside_the_receipt_records_force_full_and_drift(self) -> None:
        forced = self.decide_nightly(self.napi(), REUSE_FORCE_FULL="true")
        (self.temp / reuse.DECISION_FILE).write_text(json.dumps(forced))
        key = reuse.build_key(self.nenv(RECEIPT_WORKSPACE=str(self.workspace)))
        self.assertIs(key["force_full"], True)
        self.assertEqual(key["leg_class"], "test")
        # A forced full run is a valid later source: its drift is resolved.
        self.assertEqual(key["drift"], NIGHTLY_DRIFT)
        self.assertIsNone(key["reused_from"])

    def test_an_unknown_drift_key_is_never_a_source(self) -> None:
        unknown = self.decide_nightly(self.napi(registry_sha=None))
        (self.temp / reuse.DECISION_FILE).write_text(json.dumps(unknown))
        key = reuse.build_key(self.nenv(RECEIPT_WORKSPACE=str(self.workspace)))
        self.assertIsNone(key["drift"])

    def test_an_org_ci_key_is_unchanged(self) -> None:
        key = reuse.build_key(self.env(RECEIPT_WORKSPACE=str(self.workspace)))
        for field in ("drift", "force_full", "leg_class"):
            self.assertNotIn(field, key)

    def test_the_floating_reference_is_the_registry_snapshot(self) -> None:
        run = _load_run_py()
        repository = run.REGISTRY_URL.removeprefix("https://github.com/").removesuffix(
            ".git"
        )
        self.assertIn(
            (repository, run.REGISTRY_REF.removeprefix("refs/")),
            reuse.NIGHTLY_FLOATING_REFS,
        )


def _load_run_py() -> Any:
    path = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"
    spec = importlib.util.spec_from_file_location("l9_run_for_skip_safe", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


CORE_HEAD = _git(ROOT, "rev-parse", "HEAD")
SOURCE_CORE = "d" * 40
REGISTRY_REST = f"repos/Quantum-L9/.github/contents/{reuse.REGISTRY_FILE}?ref="


def core_entries() -> dict[str, dict[str, str]]:
    """Core's tree at HEAD as GitHub's recursive trees API answers it."""

    entries = {}
    for line in _git(ROOT, "ls-tree", "-r", "HEAD").splitlines():
        head, _, path = line.partition("\t")
        mode, kind, sha = head.split()
        entries[path] = {"path": path, "mode": mode, "type": kind, "sha": sha}
    return entries


def registry(lifecycle: str | None) -> dict[str, str]:
    lines = ["schema: l9.repository-registry/v1"]
    lines += ["artifact_id: l9.repository-registry/global@1", "canonical: true"]
    lines += ["repositories:"]
    for name, life in (("other", "current"), (REPO.split("/")[1], lifecycle)):
        if life is None:
            continue
        lines += [f"  - id: {name.lower()}", "    coordinate:"]
        lines += ["      provider: github", f"      organization: {REPO.split('/')[0]}"]
        lines += [f"      repository: {name}", f"    lifecycle: {life}"]
        lines += ["    class_ref: l9.repository-class/l9@1"]
    text = "\n".join(lines) + "\n"
    return {"content": reuse.base64.b64encode(text.encode()).decode()}


class NightlyInputsCase(NightlyCase):
    """Fixtures for the executed-inputs rule.

    The source ran another Core tree and another ``.github`` commit, so the tree
    rule always runs the leg in full; the shadow says what the new rule finds."""

    def drift_inputs(self, **extra: str) -> dict[str, Any]:
        found = {f"registry:{REPO}": "current", "dependencies": "locked", **extra}
        return {"inputs": found}

    def shadow(
        self,
        entries: dict[str, dict[str, str]] | None = None,
        *,
        lifecycle: str | None = "current",
        truncated: bool = False,
        env: dict[str, str] | None = None,
        receipt: dict[str, Any] | None = None,
        **key: Any,
    ) -> dict[str, Any]:
        key.setdefault("drift_inputs", self.drift_inputs())
        drift = {"inputs": {REGISTRY_INPUT: "f" * 40, "dependencies": "locked"}}
        source = self.nkey(core_sha=SOURCE_CORE, drift=drift, **key)
        api = self.napi(
            archive=self.archive(
                self.nreceipt(core_sha=SOURCE_CORE, **(receipt or {})), source
            ),
            run={"head_sha": SOURCE_CORE},
            source_core_tree="8" * 40,
        )
        api.answers[f"repos/{CORE_REPO}/git/commits/{CORE_HEAD}"] = {
            "tree": {"sha": NIGHTLY_CORE_TREE}
        }
        api.answers[f"repos/{CORE_REPO}/git/trees/{SOURCE_CORE}?recursive=1"] = {
            "tree": list((entries or core_entries()).values()),
            "truncated": truncated,
        }
        api.answers[REGISTRY_REST + REGISTRY_SHA] = registry(lifecycle)
        self.decision = reuse.decide_nightly(
            self.nenv(CORE_SHA=CORE_HEAD, **(env or {})),
            self.workspace,
            api,
            lambda: _validate_ok,
            now=self.NOW,
            core_checkout=ROOT,
        )
        # Whatever the shadow finds, this change skips nothing.
        self.assertFalse(self.decision["reused"], self.decision)
        shadow = self.decision["shadow"]
        return shadow if isinstance(shadow, dict) else {}


class NightlyInputsShadowTests(NightlyInputsCase):
    """P2 L-F: the executed-inputs rule, recorded beside the tree rule."""

    def test_equal_inputs_under_another_tree_would_reuse_and_do_not(self) -> None:
        shadow = self.shadow()
        self.assertTrue(shadow["would_reuse"], shadow)
        self.assertEqual(NIGHTLY_RUN, shadow["source_run_id"])
        self.assertEqual("nightly_same_inputs", shadow["rule"])
        self.assertRegex(shadow["source_receipt_sha256"], r"^[0-9a-f]{64}$")

    def test_a_change_no_leg_reads_keeps_the_match(self) -> None:
        for path in (
            "docs/new.md",
            "tests/tools/test_new.py",
            "AGENTS.md",
            ".github/workflows/org-ci.yml",
            "tools/l9_bindings/converge.py",
        ):
            with self.subTest(path=path):
                entries = core_entries()
                changed = {"path": path, "mode": "100644", "type": "blob"}
                entries[path] = {**changed, "sha": "9" * 40}
                self.assertTrue(self.shadow(entries)["would_reuse"])

    def test_each_executed_core_input_forces_the_leg(self) -> None:
        for path in (
            ".github/actions/run-repository-verification/run.py",
            ".github/workflows/nightly-full-suite.yml",
            ".l9/pr-classes.json",
            "tools/analyze_receipt.py",
            "tools/l9_repo/contract.py",
            "presets/yaml/.yamllint.yml",
            "a/path/nobody/listed.txt",
        ):
            with self.subTest(path=path):
                entries = core_entries()
                changed = {"path": path, "mode": "100644", "type": "blob"}
                entries[path] = {**changed, "sha": "9" * 40}
                shadow = self.shadow(entries)
                self.assertFalse(shadow["would_reuse"])
                reason = shadow["refused"][0]["reason"]
                self.assertIn("other executed inputs", reason)
        entries = core_entries()
        entries["tools/analyze_receipt.py"]["mode"] = "100755"
        self.assertFalse(self.shadow(entries)["would_reuse"])

    def test_every_other_coordinate_still_forces_the_leg(self) -> None:
        cases: dict[str, dict[str, Any]] = {
            "registry entry": {"lifecycle": "retired"},
            "left the registry": {"lifecycle": None},
            "consumer revision": {"receipt": {"tested_revision": "1" * 40}},
            "consumer tree": {"tree": "1" * 40},
            "runner image": {"runner_image": "other/1"},
            "locked dependencies": {"drift_inputs": {"inputs": {}}},
            "older key": {"drift_inputs": None},
            "failed source": {"receipt": {"verdict": {"result": "fail"}}},
            "reused source": {"reused_from": {"run_id": 1}},
            "truncated tree": {"truncated": True},
        }
        for name, case in cases.items():
            with self.subTest(case=name):
                self.assertFalse(self.shadow(**case)["would_reuse"])

    def test_a_suite_that_names_the_github_repository_keeps_its_commit(self) -> None:
        text = "test:\n\tgit clone https://github.com/Quantum-L9/.github\n"
        (self.workspace / "Makefile").write_text(text, encoding="utf-8")
        _git(self.workspace, "add", "Makefile")
        _git(self.workspace, "commit", "-q", "-m", "clone")
        self.revision = _git(self.workspace, "rev-parse", "HEAD")
        shadow = self.shadow()
        self.assertIn(REGISTRY_INPUT, shadow["drift_inputs"]["inputs"])
        self.assertFalse(shadow["would_reuse"])

    def test_no_shadow_where_the_leg_may_never_skip(self) -> None:
        for env in (
            {"REUSE_FORCE_FULL": "true"},
            {"REUSE_LEG_CLASS": "security"},
            {"REUSE_DRIFT_INPUTS": "not json"},
        ):
            with self.subTest(env=env):
                self.assertEqual({}, self.shadow(env=env))

    def test_the_key_records_the_inputs(self) -> None:
        shadow = self.shadow()
        env = self.nenv(CORE_SHA=CORE_HEAD)
        (self.tmp / reuse.DECISION_FILE).write_text(json.dumps(self.decision))
        env["RUNNER_TEMP"] = str(self.tmp)
        key = reuse.build_key(env)
        self.assertEqual(shadow["core_inputs"], key["core_inputs"])
        self.assertEqual(self.drift_inputs(), key["drift_inputs"])
        self.assertEqual(NIGHTLY_RUN, key["shadow_reuse"]["run_id"])
        self.assertIsNone(key["reused_from"])

    def test_the_digest_is_read_from_git_objects(self) -> None:
        digest = reuse.core_inputs_digest(ROOT, CORE_HEAD)
        self.assertRegex(digest, r"^sha256:[0-9a-f]{64}$")
        with self.assertRaises(reuse.ReuseRefused):
            reuse.core_inputs_digest(ROOT, "0" * 40)

    #: Named by a module a leg runs, but not read by the leg.
    NAMED_NOT_READ = {
        # receipt_reuse compares it with the path GitHub reports for a run.
        ".github/workflows/org-ci.yml",
        # The same, for a repository's own night (NIGHTLY_CALLED).
        ".github/workflows/self-nightly.yml",
        # pr_test_scope compares it with a changed path (WHOLE_SUITE_WORKFLOWS);
        # it never opens it.
        ".github/workflows/self-ci.yml",
        # nightly_apply names it for its own receipt gate. A leg only imports that
        # module, through target_visibility's GitHub transport.
        ".github/workflows/nightly-deep.yml",
        # The word "tests" as a consumer's directory name, not an import.
        "tests/__init__.py",
    }

    def test_no_module_a_leg_runs_reaches_an_excluded_path(self) -> None:
        """The exclusion list is proved from the code, not asserted.

        From the four programs a leg starts, follow imports and every literal
        that names a Core file. None may reach a path the digest leaves out,
        except the exact names above, so a new one fails here."""

        tracked = _git(ROOT, "ls-files").splitlines()
        graph = scope_tool.Graph(ROOT, [p for p in tracked if p.endswith(".py")])
        graph.link()
        by_name: dict[str, set[str]] = {}
        for path in tracked:
            by_name.setdefault(path.rsplit("/", 1)[-1], set()).add(path)
        suffixes = (".py", ".sh", ".mjs", ".json", ".yaml", ".yml")
        reached = {
            ".github/actions/run-repository-verification/run.py",
            ".github/actions/checkout-external/checkout.py",
            "tools/receipt_reuse.py",
            "tools/analyze_receipt.py",
        }
        todo = sorted(reached)
        while todo:
            current = todo.pop()
            found = set(graph.imports.get(current, ()))
            for literal in graph.literals.get(current, ()):
                name = literal.rsplit("/", 1)[-1]
                if not name.endswith(suffixes) or literal == "__init__.py":
                    continue
                for path in by_name.get(name, ()):
                    # A bare name (the leg's own artifact files) also matches
                    # fixtures; a test file counts only when named by its path.
                    bare_fixture = name == literal and path.startswith("tests/")
                    if path.endswith(literal) and not bare_fixture:
                        found.add(path)
            for path in found - reached:
                reached.add(path)
                todo.append(path)
        self.assertIn("tools/l9_repo/contract.py", reached)
        self.assertIn(".l9/pr-classes.json", reached)
        excluded = {p for p in reached if not reuse.executed_by_a_leg(p)}
        self.assertEqual(self.NAMED_NOT_READ, excluded)


class NightlyShadowReceiptTests(unittest.TestCase):
    """F-742-1: "agrees" means this leg's own receipt meets a source's bar.

    The receipts are two real nightly legs', one a pass and one incomplete, held
    to Core's real validator; only their attached files are written here."""

    LEGS = ROOT / "tests/fixtures/nightly-shadow/full-suite-49263986485-1"
    PASS, INCOMPLETE = "quantum-l9-.github", "quantum-l9-l9-harness"
    FILES = {"phases": b"[]", "test_scope": b'{"action": "full"}'}

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.out = self.temp / reuse.RECEIPT_DIR
        self.out.mkdir()

    def write(self, leg: str, scope: bytes | None = None) -> dict[str, Any]:
        stem = "l9-core-analyze-receipt-49263986485-1-nightly-full-suite-"
        path = self.LEGS / f"{stem}{leg}" / reuse.RECEIPT_FILE
        receipt: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        files = {**self.FILES, **({"test_scope": scope} if scope else {})}
        raw = receipt["raw_report"]
        for entry, data in files.items():
            raw[entry]["sha256"] = hashlib.sha256(data).hexdigest()
            raw[entry]["bytes"] = len(data)
            (self.out / raw[entry]["file"]).write_bytes(data)
        raw["expected_tests"] = None
        (self.out / reuse.RECEIPT_FILE).write_text(json.dumps(receipt), "utf-8")
        return receipt

    def report(self, receipt: dict[str, Any], status: str = "pass") -> str:
        """What ``receipt_reuse.py key`` prints for this leg."""

        decision = {
            "rule": reuse.NIGHTLY_RULE,
            "reused": False,
            "shadow": {"would_reuse": True, "source_run_id": NIGHTLY_RUN},
        }
        (self.temp / reuse.DECISION_FILE).write_text(json.dumps(decision), "utf-8")
        env = {
            "RUNNER_TEMP": str(self.temp),
            "RECEIPT_VERIFY_STATUS": status,
            "RECEIPT_WORKSPACE": str(ROOT),
            "RECEIPT_REPOSITORY": receipt["repository"],
            "RECEIPT_MATRIX_ID": receipt["matrix_id"],
        }
        # The leg's checkout is the revision its receipt names.
        real = reuse._git
        out = io.StringIO()
        with (
            mock.patch.object(
                reuse,
                "_git",
                lambda where, *args: (
                    receipt["tested_revision"]
                    if args[-1] == "HEAD"
                    else real(where, *args)
                ),
            ),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(0, reuse.cmd_key(env))
        self.assertTrue((self.out / reuse.KEY_FILE).is_file())
        self.assertEqual(1, out.getvalue().count("\n"))
        self.assertNotIn("::", out.getvalue())
        return out.getvalue()

    def test_a_pass_receipt_agrees(self) -> None:
        line = self.report(self.write(self.PASS))
        self.assertIn("agrees", line)
        self.assertIn(f"run {NIGHTLY_RUN}", line)

    def test_a_passing_status_with_an_incomplete_receipt_is_a_mismatch(self) -> None:
        receipt = self.write(self.INCOMPLETE)
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertEqual("pass", receipt["verdict"]["repository_verification"])
        line = self.report(receipt)
        self.assertIn("MISMATCH", line)
        self.assertIn("verdict is not pass", line)
        self.assertNotIn("agrees", line)

    def test_whatever_a_source_is_refused_for_is_a_mismatch(self) -> None:
        receipt = self.write(self.PASS)
        self.assertIn("MISMATCH", self.report(receipt, "fail"))
        self.assertIn("MISMATCH", self.report(receipt, ""))
        self.assertIn("MISMATCH", self.report({**receipt, "matrix_id": "other"}))
        (self.out / "phases.json").write_bytes(b"[1]")
        self.assertIn("MISMATCH", self.report(receipt))
        (self.out / "phases.json").unlink()
        self.assertIn("MISMATCH", self.report(receipt))
        scoped = self.write(self.PASS, scope=b'{"action": "scoped"}')
        self.assertIn("MISMATCH", self.report(scoped))
        for text in ("not json", "[]", "{}"):
            (self.out / reuse.RECEIPT_FILE).write_text(text, "utf-8")
            self.assertIn("MISMATCH", self.report(receipt))
        (self.out / reuse.RECEIPT_FILE).unlink()
        self.assertIn("MISMATCH", self.report(receipt))


class NightlyShadowFailureTests(NightlyCase):
    """F-742-2: nothing that goes wrong in the shadow touches the decision."""

    def decision(self, api: Any) -> dict[str, Any]:
        found: dict[str, Any] = reuse.decide_nightly(
            self.nenv(CORE_SHA=CORE_HEAD),
            self.workspace,
            api,
            lambda: _validate_ok,
            now=self.NOW,
            core_checkout=ROOT,
        )
        return found

    def broken(self, path: str, error: Exception) -> Any:
        """GitHub with one more-than-the-tree-rule read that raises ``error``."""

        api = self.napi(
            archive=self.archive(
                self.nreceipt(core_sha=SOURCE_CORE),
                self.nkey(
                    core_sha=SOURCE_CORE,
                    drift_inputs={
                        "inputs": {f"registry:{REPO}": "current"},
                    },
                ),
            ),
            run={"head_sha": SOURCE_CORE},
            source_core_tree="8" * 40,
        )
        api.answers[f"repos/{CORE_REPO}/git/commits/{CORE_HEAD}"] = {
            "tree": {"sha": NIGHTLY_CORE_TREE}
        }
        api.answers[REGISTRY_REST + REGISTRY_SHA] = registry("current")
        real = api.json

        def read(asked: str) -> Any:
            if asked.startswith(path):
                raise error
            return real(asked)

        api.json = read
        return api

    ERRORS = (
        http.client.IncompleteRead(b"half"),
        http.client.BadStatusLine("garbage"),
        RuntimeError("anything"),
        RecursionError("deep"),
        TypeError("shape"),
    )

    def test_a_failed_registry_read_is_recorded_and_the_decision_stands(self) -> None:
        for error in self.ERRORS:
            with self.subTest(error=type(error).__name__):
                decision = self.decision(self.broken(REGISTRY_REST, error))
                self.assertFalse(decision["reused"])
                self.assertIn("no nightly run of the last", decision["reason"])
                self.assertEqual(REGISTRY_SHA, self.commit_of(decision["drift"]))
                self.assertIn(type(error).__name__, decision["shadow"]["reason"])
                self.assertFalse(decision["shadow"]["would_reuse"])

    def commit_of(self, drift: dict[str, Any]) -> str:
        found: str = drift["inputs"][REGISTRY_INPUT]
        return found

    def test_one_unreadable_source_is_refused_and_the_decision_stands(self) -> None:
        listing = f"repos/{CORE_REPO}/git/trees/{SOURCE_CORE}"
        for error in self.ERRORS:
            with self.subTest(error=type(error).__name__):
                api = self.broken(listing, error)
                with mock.patch.object(
                    reuse,
                    "_narrow_drift",
                    lambda *_: {"inputs": {f"registry:{REPO}": "current"}},
                ):
                    decision = self.decision(api)
                self.assertEqual(REGISTRY_SHA, self.commit_of(decision["drift"]))
                refused = decision["shadow"]["refused"]
                self.assertEqual([NIGHTLY_RUN], [item["run_id"] for item in refused])
                self.assertIn(type(error).__name__, refused[0]["reason"])


class NightlyShadowGithubReadTests(NightlyInputsCase):
    """F-742-3: the ``.github`` commit leaves the key only when the consumer's
    tracked files were searched and none can name that repository."""

    def suite(self, files: dict[str, str]) -> bool:
        """Whether the commit is still in the shadow's inputs for ``files``."""

        for path, text in files.items():
            target = self.workspace / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        _git(self.workspace, "add", "-f", *files)
        _git(self.workspace, "commit", "-q", "-m", "suite")
        self.revision = _git(self.workspace, "rev-parse", "HEAD")
        self.tree = _git(self.workspace, "rev-parse", "HEAD^{tree}")
        shadow = self.shadow()
        kept = REGISTRY_INPUT in shadow["drift_inputs"]["inputs"]
        self.assertEqual(not kept, shadow["would_reuse"], shadow)
        _git(self.workspace, "rm", "-q", "-r", *files)
        _git(self.workspace, "commit", "-q", "-m", "undo")
        return kept

    def test_a_script_the_makefile_runs_keeps_the_commit(self) -> None:
        clone = "git clone https://github.com/Quantum-L9/.github law\n"
        files = {"Makefile": "test:\n\tsh scripts/law.sh\n", "scripts/law.sh": clone}
        self.assertTrue(self.suite(files))

    def test_every_spelling_keeps_the_commit(self) -> None:
        for text in (
            "git clone https://github.com/quantum-l9/.github",
            "git clone https://github.com/$(ORG)/.github.git",
            "git clone https://github.com/$ORG/.github",
            "gh api repos/${owner}/.github/contents/semantics",
            'api(f"repos/{owner}/.github")',
            'api("repos/" + owner + "/.github/contents/x")',
            'api("repos/%s/.github" % owner)',
            "curl https://api.github.com/repos/Quantum-L9%2F.github",
            'REPO = ".github"',
            "REPO=.github",
            "repository: .github",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.suite({"scripts/law.sh": text + "\n"}))

    def test_a_file_that_cannot_reach_it_does_not_keep_the_commit(self) -> None:
        named = "# Managed by Quantum-L9/.github\n"
        for path, text in (
            ("scripts/a.sh", 'cat "$ROOT/.github/workflows/ci.yml"\n'),
            ("scripts/a.py", 'ROOT / ".github" / "workflows"\n'),
            ("scripts/b.py", 'URL = "https://api.github.com/repos/x/y"\n'),
            ("docs/law.md", named),
            (".github/CODEOWNERS", named),
            (".github/dependabot.yml", named),
            (".github/workflows/governance.yml", named),
        ):
            with self.subTest(path=path, text=text):
                self.assertFalse(self.suite({path: text}))

    def test_what_cannot_be_searched_keeps_the_commit(self) -> None:
        may_read = reuse._suite_may_read
        self.assertFalse(may_read(self.workspace, "Quantum-L9/.github"))
        self.assertTrue(may_read(self.tmp / "absent", "Quantum-L9/.github"))
        (self.workspace / "note.txt").write_text("the .github directory\n", "utf-8")
        _git(self.workspace, "add", "note.txt")
        _git(self.workspace, "commit", "-q", "-m", "note")
        self.assertFalse(may_read(self.workspace, "Quantum-L9/.github"))
        with mock.patch.object(reuse, "SUITE_SEARCH_MAX_BYTES", 1):
            self.assertTrue(may_read(self.workspace, "Quantum-L9/.github"))
        # A submodule's files are not in this tree.
        link = f"160000,{'a' * 40},vendor/law"
        _git(self.workspace, "update-index", "--add", "--cacheinfo", link)
        _git(self.workspace, "commit", "-q", "-m", "submodule")
        self.assertTrue(may_read(self.workspace, "Quantum-L9/.github"))


class UnreadableMemberTests(unittest.TestCase):
    """F-684-1: zipfile raises RuntimeError for a member with the encryption
    flag. Reading a proving artifact refuses; it never raises anything else."""

    def test_an_encrypted_member_is_refused_not_raised(self) -> None:
        class Encrypted:
            def read(self, name: str) -> bytes:
                raise RuntimeError(f"File {name!r} is encrypted, password required")

        with self.assertRaises(reuse.ReuseRefused) as raised:
            reuse._member(Encrypted(), "l9-core-reuse-key.json")  # type: ignore[arg-type]
        self.assertIn("unreadable", str(raised.exception))


class CommandTests(ReuseCase):
    def test_locate_writes_outputs_and_the_decision_file(self) -> None:
        output = self.tmp / "output"
        env = self.env(GITHUB_OUTPUT=str(output), GITHUB_WORKSPACE=str(self.workspace))
        seen: dict[str, Any] = {}
        original = reuse.decide

        def fake(env_: Any, workspace: Path, api: Any, loader: Any) -> Any:
            seen["workspace"] = workspace
            return original(
                self.env(), workspace, self.api(), lambda: _validate_ok, now=NOW
            )

        reuse.decide = fake
        try:
            self.assertEqual(0, reuse.cmd_locate(env))
        finally:
            reuse.decide = original
        # The workspace comes from the runner, never from an argument.
        self.assertEqual(self.workspace, seen["workspace"])
        lines = dict(
            line.split("=", 1)
            for line in output.read_text(encoding="utf-8").splitlines()
        )
        self.assertEqual("true", lines["reused"])
        self.assertEqual(str(SOURCE_RUN), lines["source-run-id"])
        record = json.loads((self.temp / "l9-receipt-reuse.json").read_text())
        self.assertEqual("l9.core-receipt-reuse/v1", record["schema"])

    def test_the_key_names_this_verification_and_its_reuse(self) -> None:
        out = self.temp / "l9-analyze-receipt"
        out.mkdir()
        env = self.env(RECEIPT_WORKSPACE=str(self.workspace))
        env.pop("REUSE_MATRIX_ID")
        env["RECEIPT_MATRIX_ID"] = MATRIX
        self.assertEqual(0, reuse.cmd_key(env))
        key = json.loads((out / "l9-core-reuse-key.json").read_text())
        self.assertEqual(self.key(), key)
        # A job that reused evidence records the source and is never a source.
        (self.temp / "l9-receipt-reuse.json").write_text(
            json.dumps({"reused": True, "source_run_id": SOURCE_RUN,
                        "source_receipt_sha256": "f" * 64}),
            encoding="utf-8",
        )  # fmt: skip
        reuse.cmd_key(env)
        key = json.loads((out / "l9-core-reuse-key.json").read_text())
        self.assertEqual({"run_id": SOURCE_RUN, "receipt_sha256": "f" * 64},
                         key["reused_from"])  # fmt: skip

    def test_an_unreadable_decision_marks_the_key_reused(self) -> None:
        out = self.temp / "l9-analyze-receipt"
        out.mkdir()
        (self.temp / "l9-receipt-reuse.json").write_text("{not json", encoding="utf-8")
        env = self.env(RECEIPT_WORKSPACE=str(self.workspace))
        reuse.cmd_key(env)
        key = json.loads((out / "l9-core-reuse-key.json").read_text())
        self.assertIsNotNone(key["reused_from"])

    def test_the_validator_is_cores_own(self) -> None:
        validate = reuse.load_validator(ROOT)
        self.assertTrue(validate({"schema": "nope"}))

    def test_the_source_check_uses_the_writers_own_validate(self) -> None:
        """analyze_receipt.validate, the writer's own rules, never a copy."""
        receipt_tool = _load("l9_reuse_test_receipt", RECEIPT_TOOL)
        self.assertEqual(
            receipt_tool.validate.__code__.co_filename,
            reuse.load_validator(ROOT).__code__.co_filename,
        )


class NoPathArgumentTests(unittest.TestCase):
    """Every path comes from the runner's environment, never from argv."""

    def test_the_commands_take_no_path_argument(self) -> None:
        for argv in (
            ["locate", "--workspace", "/etc"],
            ["key", "--out", "/etc"],
            ["locate", "/etc"],
        ):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                reuse.main(argv)

    def test_the_key_needs_the_runner_temp(self) -> None:
        self.assertEqual(1, reuse.cmd_key({}))


class ApiTests(unittest.TestCase):
    def test_the_token_never_follows_a_redirect(self) -> None:
        api = reuse.Api("https://api.github.com", "secret")
        request = api._request("https://api.github.com/x")
        self.assertNotIn("Authorization", request.headers)
        self.assertEqual("Bearer secret", request.unredirected_hdrs["Authorization"])


if __name__ == "__main__":
    unittest.main()

"""The release reuses main's own test receipt for the exact commit and tree.

``suite_receipt.qualify`` finds the nightly full-suite leg receipt Core's own
CI wrote for the release commit; ``build --phases run --test-receipt`` then
skips the make-v1 ``test`` phase, and only that phase, and records the receipt
it relied on in the build record and the release notes. Every doubt refuses,
and a refusal runs every phase: each refusal case and the reuse case are
proven here. GitHub is the only fake (``FakeApi``, answers by path); git, Make
and the build run for real.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import io
import json
import os
import pathlib
import sys
import unittest
import unittest.mock as mock
import zipfile
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from support import REPOSITORY, FakeGitHub, Fixture, temporary  # noqa: E402
from test_build_phases import consumer  # noqa: E402

from l9_release import build, gitops, publish, suite_receipt  # noqa: E402
from l9_release.__main__ import run  # noqa: E402
from l9_release.errors import ReleaseRefused  # noqa: E402

CORE = suite_receipt.CORE_REPOSITORY
RUN = 50778413742
NOW = datetime.datetime(2026, 12, 21, 12, tzinfo=datetime.timezone.utc)
LEG = suite_receipt.matrix_id(REPOSITORY)
REUSE = suite_receipt.reuse_module()
RUNS_PATH = (
    f"repos/{CORE}/actions/workflows/{suite_receipt.NIGHTLY_WORKFLOW}/runs"
    f"?status=completed&per_page={suite_receipt.RUNS_PAGE}"
)
PHASES = b'{"phases": []}\n'


def _valid(receipt: Any) -> list[str]:
    return []


class FakeApi:
    """GitHub answers by path; an unknown path is a failed read."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.paths: list[str] = []

    def _get(self, path: str) -> Any:
        self.paths.append(path)
        if path not in self.answers:
            raise REUSE.ReuseRefused(f"GitHub read failed ({path}): 404")
        return self.answers[path]

    def json(self, path: str) -> Any:
        return self._get(path)

    def read(self, path: str, limit: int = 0) -> bytes:
        value = self._get(path)
        assert isinstance(value, bytes)
        return value


class QualifyCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = temporary()
        self.addCleanup(self._tmp.cleanup)
        self.base = pathlib.Path(self._tmp.name)
        self.fixture = Fixture(self.base)
        patcher = mock.patch.dict(
            os.environ,
            {
                **self.fixture.env(),
                "PHASE_LOG": str(self.base / "phases.log"),
                "FAIL_PHASE": "",
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.commit = consumer(self.fixture, "make-v1", "rev-a")
        self.tree = suite_receipt.tree_of(self.fixture.work, self.commit)
        assert self.tree is not None

    # --- what Core's nightly run serves ---------------------------------------

    def receipt(self, **overrides: Any) -> dict[str, Any]:
        receipt: dict[str, Any] = {
            "schema": "l9.core-analyze-receipt/v4",
            "repository": REPOSITORY,
            "run_id": RUN,
            "run_attempt": 1,
            "event": "schedule",
            "matrix_id": LEG,
            "tested_revision": self.commit,
            "verdict": {"result": "pass", "repository_verification": "pass"},
            "raw_report": {
                "phases": {
                    "file": "phases.json",
                    "sha256": hashlib.sha256(PHASES).hexdigest(),
                },
                "test_scope": None,
            },
        }
        receipt.update(overrides)
        return receipt

    def key(self, **overrides: Any) -> dict[str, Any]:
        key: dict[str, Any] = {
            "schema": "l9.core-reuse-key/v1",
            "repository": REPOSITORY,
            "tested_revision": self.commit,
            "tree": self.tree,
            "matrix_id": LEG,
            "reused_from": None,
        }
        key.update(overrides)
        return key

    def archive(
        self,
        receipt: dict[str, Any] | None = None,
        key: dict[str, Any] | None = None,
        extra: dict[str, bytes] | None = None,
        phases: bytes = PHASES,
    ) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(REUSE.RECEIPT_FILE, json.dumps(receipt or self.receipt()))
            archive.writestr(REUSE.KEY_FILE, json.dumps(key or self.key()))
            archive.writestr("phases.json", phases)
            for name, data in (extra or {}).items():
                archive.writestr(name, data)
        return buffer.getvalue()

    def run_entry(self, run_id: int = RUN, **overrides: Any) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "id": run_id,
            "run_attempt": 1,
            "status": "completed",
            "event": "schedule",
            "path": f".github/workflows/{suite_receipt.NIGHTLY_WORKFLOW}",
            "head_branch": "main",
            "created_at": "2026-12-20T03:00:00Z",
            "html_url": f"https://github.com/{CORE}/actions/runs/{run_id}",
        }
        entry.update(overrides)
        return entry

    def api(
        self,
        archive: bytes | None = None,
        runs: list[dict[str, Any]] | None = None,
        archives: dict[int, bytes] | None = None,
    ) -> FakeApi:
        runs = runs if runs is not None else [self.run_entry()]
        answers: dict[str, Any] = {
            f"repos/{CORE}": {"default_branch": "main"},
            RUNS_PATH: {"workflow_runs": runs},
        }
        served = archives if archives is not None else {RUN: archive or self.archive()}
        for run_id, data in served.items():
            name = f"{REUSE.RECEIPT_ARTIFACT_PREFIX}{run_id}-1-{LEG}"
            answers[f"repos/{CORE}/actions/runs/{run_id}/artifacts?per_page=100"] = {
                "artifacts": [{"id": run_id + 1, "name": name, "expired": False}]
            }
            answers[f"repos/{CORE}/actions/artifacts/{run_id + 1}/zip"] = data
        return FakeApi(answers)

    def qualify(self, api: Any, **overrides: Any) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "workspace": self.fixture.work,
            "repository": REPOSITORY,
            "commit": self.commit,
            "api": api,
            "reuse": REUSE,
            "validate": _valid,
            "now": NOW,
        }
        arguments.update(overrides)
        return suite_receipt.qualify(**arguments)

    def refused(self, record: dict[str, Any], reason: str) -> None:
        self.assertIs(False, record["qualified"], record)
        self.assertIsNone(record["receipt"])
        found = [record["reason"], *(item["reason"] for item in record["refused"])]
        self.assertTrue(
            any(reason in text for text in found), f"{reason!r} not in {found}"
        )


class ReuseTests(QualifyCase):
    def test_a_passing_full_leg_at_the_exact_commit_and_tree_qualifies(self) -> None:
        data = self.archive()
        record = self.qualify(self.api(data))
        self.assertIs(True, record["qualified"], record)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            receipt_bytes = archive.read(REUSE.RECEIPT_FILE)
        self.assertEqual(
            {
                "run_id": RUN,
                "run_attempt": 1,
                "run_url": f"https://github.com/{CORE}/actions/runs/{RUN}",
                "run_event": "schedule",
                "run_created_at": "2026-12-20T03:00:00Z",
                "matrix_id": LEG,
                "commit": self.commit,
                "tree": self.tree,
                "verdict": "pass",
                "receipt_sha256": hashlib.sha256(receipt_bytes).hexdigest(),
            },
            record["receipt"],
        )
        self.assertEqual(suite_receipt.SCHEMA, record["schema"])
        self.assertEqual(self.tree, record["tree"])

    def test_a_refused_newer_run_falls_through_to_an_older_qualifying_one(
        self,
    ) -> None:
        newer = self.run_entry(RUN + 10, created_at="2026-12-21T03:00:00Z")
        stale_receipt = self.receipt(run_id=RUN + 10, verdict={"result": "incomplete"})
        api = self.api(
            runs=[self.run_entry(), newer],
            archives={
                RUN + 10: self.archive(stale_receipt),
                RUN: self.archive(),
            },
        )
        record = self.qualify(api)
        self.assertIs(True, record["qualified"], record)
        self.assertEqual(RUN, record["receipt"]["run_id"])
        self.assertEqual([RUN + 10], [item["run_id"] for item in record["refused"]])

    def test_a_workflow_dispatch_run_qualifies(self) -> None:
        api = self.api(runs=[self.run_entry(event="workflow_dispatch")])
        self.assertIs(True, self.qualify(api)["qualified"])


class OwnNightTests(QualifyCase):
    """The receipt of a repository that ran Core's nightly on itself (section 113)."""

    CORE_SHA = "c" * 40

    def own(self, revision: str = CORE_SHA, **run: Any) -> dict[str, Any]:
        called = f"{CORE}/.github/workflows/self-nightly.yml@{revision}"
        entry = self.run_entry(
            **{
                "path": f".github/workflows/{suite_receipt.OWN_WORKFLOW}",
                "head_sha": self.commit,
                "referenced_workflows": [{"path": called, "sha": revision}],
                **run,
            }
        )
        own = self.api(self.archive(self.receipt(core_sha=self.CORE_SHA)), runs=[entry])
        own.answers = {
            path.replace(f"repos/{CORE}", f"repos/{REPOSITORY}").replace(
                suite_receipt.NIGHTLY_WORKFLOW, suite_receipt.OWN_WORKFLOW
            ): body
            for path, body in own.answers.items()
        }
        # Core has no run of it: a private repository never runs there.
        return self.qualify(self.api(runs=[]), own_api=own)

    def test_it_qualifies_when_github_records_the_call_of_that_core(self) -> None:
        record = self.own()
        self.assertIs(True, record["qualified"], record)
        self.assertEqual(self.commit, record["receipt"]["commit"])

    def test_another_core_commit_or_another_call_is_refused(self) -> None:
        self.refused(self.own("d" * 40), "does not record a call of Core's nightly")
        self.refused(self.own(referenced_workflows=[]), "does not record a call")
        self.refused(self.own(head_sha="d" * 40), "not at the release commit")
        self.refused(
            self.own(path=".github/workflows/other.yml"), "no nightly run of the last"
        )

    def test_without_its_token_only_core_is_read(self) -> None:
        api = self.api(runs=[])
        self.refused(self.qualify(api), "no nightly run of the last")
        self.assertFalse([path for path in api.paths if REPOSITORY in path])


#: The expected-tests record of a nightly leg whose shortfall is wholly declared.
DECLARED = json.dumps(
    {
        "undeclared_missing": [],
        "exclusions": [{"paths": ["docs/**"], "missing": 3}],
    }
).encode()


class DeclaredShortfallTests(QualifyCase):
    """L-2: an ``incomplete`` receipt qualifies exactly when the nightly's own
    ``analyze_receipt.enforce`` would let it stand green: every obligation but
    ``collection_complete`` satisfied, a whole test phase, and every missing
    test under a declared exclusion (Cursor-Governance's receipts are
    incomplete only by declared exclusions once its 44 orphans run)."""

    def incomplete(
        self,
        expected: bytes = DECLARED,
        missing: int = 3,
        obligation: str = "satisfied",
        counts: dict[str, Any] | None = None,
        **verdict: Any,
    ) -> tuple[dict[str, Any], dict[str, bytes]]:
        receipt = self.receipt(
            verdict={
                "result": "incomplete",
                "repository_verification": "pass",
                **verdict,
            },
            obligations=[
                {"id": "tests_passed", "status": obligation, "detail": "x"},
                {"id": "collection_complete", "status": "unsatisfied", "detail": "y"},
            ],
            completeness={
                "status": "unscoped",
                "phase": "test",
                "missing": missing,
                "reason": f"{missing} missing",
            },
            phases=[
                {
                    "phase": "test",
                    "counts": counts
                    or {
                        "status": "known",
                        "collected": 10,
                        "executed": 9,
                        "skipped": 1,
                        "deselected": 0,
                    },
                }
            ],
        )
        receipt["raw_report"]["expected_tests"] = {
            "file": "expected-tests.json",
            "sha256": hashlib.sha256(expected).hexdigest(),
        }
        return receipt, {"expected-tests.json": expected}

    def test_a_wholly_declared_shortfall_qualifies(self) -> None:
        receipt, extra = self.incomplete()
        record = self.qualify(self.api(self.archive(receipt, extra=extra)))
        self.assertIs(True, record["qualified"], record)
        self.assertEqual("incomplete", record["receipt"]["verdict"])

    def test_an_undeclared_missing_test_refuses(self) -> None:
        expected = json.dumps(
            {
                "undeclared_missing": ["a/test_x.py::T::test_y"],
                "exclusions": [{"paths": ["docs/**"], "missing": 2}],
            }
        ).encode()
        receipt, extra = self.incomplete(expected)
        self.refused(
            self.qualify(self.api(self.archive(receipt, extra=extra))),
            "fall under no declared exclusion",
        )

    def test_accounting_that_does_not_add_up_refuses(self) -> None:
        receipt, extra = self.incomplete(missing=5)
        self.refused(
            self.qualify(self.api(self.archive(receipt, extra=extra))),
            "does not add up",
        )

    def test_another_unmet_obligation_refuses(self) -> None:
        receipt, extra = self.incomplete(obligation="unsatisfied")
        self.refused(
            self.qualify(self.api(self.archive(receipt, extra=extra))),
            "obligation tests_passed is unsatisfied",
        )

    def test_a_test_phase_that_stopped_early_refuses(self) -> None:
        counts = {
            "status": "known",
            "collected": 10,
            "executed": 5,
            "skipped": 0,
            "deselected": 0,
        }
        receipt, extra = self.incomplete(counts=counts)
        self.refused(
            self.qualify(self.api(self.archive(receipt, extra=extra))),
            "stopped before running every collected test",
        )

    def test_a_missing_or_altered_expected_tests_record_refuses(self) -> None:
        receipt, _extra = self.incomplete()
        self.refused(
            self.qualify(self.api(self.archive(receipt))), "expected-tests.json"
        )
        receipt, _extra = self.incomplete()
        altered = {"expected-tests.json": DECLARED + b" "}
        self.refused(
            self.qualify(self.api(self.archive(receipt, extra=altered))),
            "does not match its recorded sha256",
        )

    def test_a_verification_that_did_not_run_to_pass_refuses(self) -> None:
        receipt, extra = self.incomplete(repository_verification="fail")
        self.refused(
            self.qualify(self.api(self.archive(receipt, extra=extra))),
            "did not run repository verification",
        )
        receipt, extra = self.incomplete(verification_outcome="skipped")
        self.refused(
            self.qualify(self.api(self.archive(receipt, extra=extra))),
            "skipped verification",
        )


class RefusalTests(QualifyCase):
    def test_no_receipt_for_the_leg(self) -> None:
        api = self.api()
        del api.answers[f"repos/{CORE}/actions/runs/{RUN}/artifacts?per_page=100"]
        self.refused(self.qualify(api), "404")

    def test_no_nightly_run(self) -> None:
        self.refused(self.qualify(self.api(runs=[])), "no nightly run")

    def test_each_verdict_but_pass(self) -> None:
        # An incomplete receipt qualifies only with a wholly declared shortfall
        # (DeclaredShortfallTests); this one carries no shortfall accounting.
        data = self.archive(
            self.receipt(
                verdict={"result": "incomplete", "repository_verification": "pass"}
            )
        )
        self.refused(self.qualify(self.api(data)), "incomplete")
        for verdict in (
            {"result": "fail", "repository_verification": "fail"},
            {"result": "cancelled", "repository_verification": "cancelled"},
            {"result": "unknown", "repository_verification": "unknown"},
        ):
            with self.subTest(verdict=verdict["result"]):
                data = self.archive(self.receipt(verdict=verdict))
                self.refused(self.qualify(self.api(data)), "verdict is not pass")

    def test_a_verification_that_did_not_run_to_pass(self) -> None:
        for state in ("skipped", "not_applicable", "fail"):
            with self.subTest(repository_verification=state):
                verdict = {"result": "pass", "repository_verification": state}
                data = self.archive(self.receipt(verdict=verdict))
                self.refused(
                    self.qualify(self.api(data)), "did not run repository verification"
                )

    def test_a_skipped_leg_that_reused_another_run(self) -> None:
        key = self.key(reused_from={"run_id": RUN - 1})
        self.refused(
            self.qualify(self.api(self.archive(key=key))),
            "skipped verification and reused",
        )

    def test_another_commit(self) -> None:
        other = "f" * 40
        data = self.archive(self.receipt(tested_revision=other))
        self.refused(self.qualify(self.api(data)), "tested_revision")
        data = self.archive(key=self.key(tested_revision=other))
        self.refused(self.qualify(self.api(data)), "reuse key tested_revision")

    def test_another_tree(self) -> None:
        data = self.archive(key=self.key(tree="e" * 40))
        self.refused(self.qualify(self.api(data)), "reuse key tree")

    def test_another_repository(self) -> None:
        data = self.archive(self.receipt(repository="Quantum-L9/other"))
        self.refused(self.qualify(self.api(data)), "receipt repository")
        data = self.archive(key=self.key(repository="Quantum-L9/other"))
        self.refused(self.qualify(self.api(data)), "reuse key repository")

    def test_another_leg_or_run_identity(self) -> None:
        for field, value in (("matrix_id", "nightly-full-suite-x-y"), ("run_id", 1)):
            with self.subTest(field=field):
                data = self.archive(self.receipt(**{field: value}))
                self.refused(self.qualify(self.api(data)), f"receipt {field}")

    def test_a_stale_run(self) -> None:
        old = self.run_entry(created_at="2026-12-13T11:59:59Z")
        self.refused(self.qualify(self.api(runs=[old])), "no nightly run")

    def test_a_run_off_the_default_branch_or_from_another_event(self) -> None:
        for override in (
            {"head_branch": "feature"},
            {"event": "pull_request"},
            {"event": "push"},
            {"status": "in_progress"},
            {"path": ".github/workflows/org-ci.yml"},
        ):
            with self.subTest(override=override):
                api = self.api(runs=[self.run_entry(**override)])
                self.refused(self.qualify(api), "no nightly run")

    def test_a_raw_report_that_does_not_match_its_digest(self) -> None:
        data = self.archive(phases=b'{"phases": ["tampered"]}\n')
        self.refused(self.qualify(self.api(data)), "does not match its recorded sha256")

    def test_a_scoped_test_phase(self) -> None:
        scope = b'{"action": "scoped"}\n'
        receipt = self.receipt()
        receipt["raw_report"]["test_scope"] = {
            "file": "test-scope.json",
            "sha256": hashlib.sha256(scope).hexdigest(),
        }
        data = self.archive(receipt, extra={"test-scope.json": scope})
        self.refused(self.qualify(self.api(data)), "ran a scope")

    def test_an_invalid_receipt(self) -> None:
        record = self.qualify(self.api(), validate=lambda receipt: ["schema mismatch"])
        self.refused(record, "the receipt is invalid")

    def test_a_reuse_key_of_another_schema(self) -> None:
        data = self.archive(key=self.key(schema="l9.core-reuse-key/v0"))
        self.refused(self.qualify(self.api(data)), "reuse key schema")

    def test_no_token(self) -> None:
        self.refused(self.qualify(None), "no GitHub token")
        self.assertIsNone(suite_receipt.api_from_token(""))

    def test_core_unreadable(self) -> None:
        self.refused(self.qualify(FakeApi({})), "could not be read")

    def test_inputs_that_name_nothing(self) -> None:
        self.refused(self.qualify(self.api(), repository="not-a-repo"), "owner/name")
        self.refused(self.qualify(self.api(), commit="HEAD"), "full lowercase")
        self.refused(self.qualify(self.api(), commit="a" * 40), "could not be read")


class ReleaseBuildReuseTests(QualifyCase):
    """``build --phases run --test-receipt`` end to end."""

    def setUp(self) -> None:
        super().setUp()
        self.log = self.base / "phases.log"

    def record(self, **overrides: Any) -> pathlib.Path:
        record = self.qualify(self.api())
        record.update(overrides)
        path = self.base / "qualified.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        return path

    def build(
        self, receipt: pathlib.Path | None, phases: str = "run", label: str = "1"
    ) -> pathlib.Path:
        out = self.base / f"dist-{label}"
        arguments = [
            "--workspace",
            str(self.fixture.work),
            "--repository",
            REPOSITORY,
            "build",
            "--out",
            str(out),
            "--scratch",
            str(self.base / f"scratch-{label}"),
            "--phases",
            phases,
        ]
        if receipt is not None:
            arguments += ["--test-receipt", str(receipt)]
        self.assertEqual(0, run(arguments, transport=FakeGitHub()))
        return out

    def ran(self) -> list[str]:
        return [line.split()[0] for line in self.log.read_text().splitlines()]

    def test_a_qualified_receipt_skips_only_the_test_phase(self) -> None:
        out = self.build(self.record())
        self.assertEqual(["setup", "validate", "check"], self.ran())
        written = json.loads((out / build.BUILD_RECORD).read_text())
        phase = written["test_phase"]
        self.assertIs(False, phase["ran"])
        self.assertEqual(RUN, phase["receipt"]["run_id"])
        self.assertEqual(self.commit, phase["receipt"]["commit"])
        self.assertEqual(self.tree, phase["receipt"]["tree"])
        self.assertEqual("pass", phase["receipt"]["verdict"])
        notes = publish.phase_provenance(written)
        self.assertIn(f"run {RUN} attempt 1", notes)
        self.assertIn(phase["receipt"]["receipt_sha256"], notes)
        self.assertIn(self.tree, notes)

    def test_every_doubt_runs_the_test_phase(self) -> None:
        cases: dict[str, pathlib.Path | None] = {
            "no record offered": None,
            "unreadable": self.base / "absent.json",
            "not qualified": self.record(qualified=False, reason="refused"),
            "another schema": self.record(schema="l9.release-test-receipt/v0"),
            "another commit": self.record(commit="a" * 40),
            "another tree": self.record(tree="b" * 40),
            "another repository": self.record(repository="Quantum-L9/other"),
        }
        bad_receipt = self.qualify(self.api())
        bad_receipt["receipt"]["tree"] = "c" * 40
        inner = self.base / "inner.json"
        inner.write_text(json.dumps(bad_receipt), encoding="utf-8")
        cases["receipt names another tree"] = inner
        for number, (label, path) in enumerate(cases.items()):
            with self.subTest(case=label):
                if self.log.exists():
                    self.log.unlink()
                out = self.build(path, label=str(number))
                self.assertEqual(["setup", "validate", "check", "test"], self.ran())
                written = json.loads((out / build.BUILD_RECORD).read_text())
                self.assertIs(True, written["test_phase"]["ran"])
                self.assertIsNone(written["test_phase"]["receipt"])
                self.assertIn("ran in a clean clone", publish.phase_provenance(written))

    def test_a_receipt_with_verified_upstream_is_refused(self) -> None:
        record = self.record()
        with self.assertRaisesRegex(ReleaseRefused, "--phases run only"):
            self.build(record, phases="verified-upstream")

    def test_only_the_test_phase_may_be_skipped(self) -> None:
        workspace, scratch = self.fixture.work, self.base / "s"
        skip = frozenset({"check"})
        with self.assertRaisesRegex(ReleaseRefused, "may be skipped"):
            build.run_phases(workspace, self.commit, 0, scratch, skip)

    def test_qualify_tests_stage_prints_its_record_and_never_refuses(self) -> None:
        printed = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"L9_RELEASE_RECEIPT_TOKEN": ""}),
            contextlib.redirect_stdout(printed),
        ):
            code = run(
                [
                    "--workspace",
                    str(self.fixture.work),
                    "--repository",
                    REPOSITORY,
                    "qualify-tests",
                ],
                transport=FakeGitHub(),
            )
        self.assertEqual(0, code)
        written = json.loads(printed.getvalue())
        self.assertIs(False, written["qualified"])
        self.assertIn("no GitHub token", written["reason"])
        self.assertEqual(self.commit, written["commit"])


class RedNightlyBlocksReleaseTests(QualifyCase):
    """R-3 (founder decision 2026-12-22, docs/RELEASING.md §4): a release needs
    test proof for its exact commit, a qualifying nightly receipt or its own
    passing test phase. A red or undeclared-incomplete leg is never proof, and
    ``publish`` releases no build that carries none."""

    def setUp(self) -> None:
        super().setUp()
        self.log = self.base / "phases.log"
        self.github = FakeGitHub()

    def engine(self, *argv: str) -> int:
        arguments = ["--workspace", str(self.fixture.work), "--repository", REPOSITORY]
        with contextlib.redirect_stdout(io.StringIO()):
            return run([*arguments, *argv], transport=self.github)

    def build(self, *options: str, label: str = "1") -> pathlib.Path:
        out = self.base / f"dist-{label}"
        scratch = str(self.base / f"scratch-{label}")
        self.engine("build", "--out", str(out), "--scratch", scratch, *options)
        return out

    def red_records(self) -> dict[str, pathlib.Path]:
        """What ``qualify`` records for a failed leg, and for one whose tests
        passed but left one test missing under no declared exclusion."""

        failed = self.receipt(
            verdict={"result": "fail", "repository_verification": "fail"}
        )
        undeclared = json.dumps(
            {"undeclared_missing": ["a/test_x.py::T::test_y"], "exclusions": []}
        ).encode()
        incomplete, extra = DeclaredShortfallTests.incomplete(
            self, undeclared, missing=1
        )
        return {
            "fail": self.record_of(self.archive(failed), "fail"),
            "undeclared incomplete": self.record_of(
                self.archive(incomplete, extra=extra), "undeclared"
            ),
        }

    def record_of(self, archive: bytes, name: str = "qualified") -> pathlib.Path:
        path = self.base / f"{name}.json"
        path.write_text(json.dumps(self.qualify(self.api(archive))), encoding="utf-8")
        return path

    def nothing_released(self) -> None:
        self.assertEqual({}, gitops.remote_tags(self.fixture.work, "origin"))
        self.assertEqual({}, self.github.releases)

    def test_each_red_leg_is_refused_for_its_own_reason(self) -> None:
        reasons = {
            "fail": "verdict is not pass",
            "undeclared incomplete": "fall under no declared exclusion",
        }
        for label, path in self.red_records().items():
            with self.subTest(receipt=label):
                self.refused(json.loads(path.read_text()), reasons[label])

    def test_a_red_leg_is_no_proof_so_a_failing_test_phase_stops_the_release(
        self,
    ) -> None:
        for label, path in self.red_records().items():
            with (
                self.subTest(receipt=label),
                mock.patch.dict(os.environ, {"FAIL_PHASE": "test"}),
            ):
                self.assertIs(False, json.loads(path.read_text())["qualified"])
                options = ("--phases", "run", "--test-receipt", str(path))
                with self.assertRaisesRegex(ReleaseRefused, "phase test failed"):
                    self.build(*options, label=label)
                self.assertFalse((self.base / f"dist-{label}").exists())
                self.nothing_released()

    def test_a_red_leg_and_an_own_passing_test_phase_release(self) -> None:
        # docs/RELEASING.md §4: the release's own `make test` is proof by its
        # exit code. It is not measured for missing tests, so a leg that is red
        # only for undeclared missing tests does not stop such a release.
        for label, path in self.red_records().items():
            with self.subTest(receipt=label):
                self.log.unlink(missing_ok=True)
                self.github = FakeGitHub()
                options = ("--phases", "run", "--test-receipt", str(path))
                out = self.build(*options, label=label)
                ran = [line.split()[0] for line in self.log.read_text().splitlines()]
                self.assertIn("test", ran)
                self.assertEqual(0, self.engine("publish", "--dist", str(out)))
                (release,) = self.github.releases.values()
                self.assertIn("ran in a clean clone of this commit", release["body"])

    def test_a_qualifying_receipt_releases(self) -> None:
        path = self.record_of(self.archive())
        out = self.build("--phases", "run", "--test-receipt", str(path))
        self.assertEqual(0, self.engine("publish", "--dist", str(out)))
        (release,) = self.github.releases.values()
        self.assertIn(f"nightly full suite, run {RUN}", release["body"])

    def test_a_build_without_test_proof_is_never_published(self) -> None:
        out = self.build("--phases", "verified-upstream")
        with self.assertRaisesRegex(ReleaseRefused, "carries no test proof"):
            self.engine("publish", "--dist", str(out))
        self.nothing_released()

    def test_a_record_whose_proof_does_not_hold_is_never_published(self) -> None:
        path = self.record_of(self.archive())
        out = self.build("--phases", "run", "--test-receipt", str(path))
        written = out / build.BUILD_RECORD
        good = json.loads(written.read_text())
        receipt = good["test_phase"]["receipt"]
        reused = {"ran": False, "reason": "x"}
        for label, phase in {
            "absent": None,
            "neither ran nor reused": {"receipt": None},
            "reused without a receipt": {**reused, "receipt": None},
            "reused for another commit": {
                **reused,
                "receipt": {**receipt, "commit": "a" * 40},
            },
        }.items():
            with self.subTest(case=label):
                written.write_text(json.dumps({**good, "test_phase": phase}))
                with self.assertRaisesRegex(ReleaseRefused, "carries no test proof"):
                    self.engine("publish", "--dist", str(out))
                self.nothing_released()


class ReproducibilityTests(unittest.TestCase):
    """``build._require_reproducible``: two rounds must be byte-identical."""

    def test_identical_rounds_pass(self) -> None:
        build._require_reproducible({"a.whl": b"x"}, {"a.whl": b"x"})

    def test_differing_or_missing_files_refuse_naming_each(self) -> None:
        first = {"a.whl": b"x", "b.tar.gz": b"y"}
        second = {"a.whl": b"z", "c.txt": b"w"}
        with self.assertRaises(ReleaseRefused) as raised:
            build._require_reproducible(first, second)
        message = str(raised.exception)
        self.assertIn("build is not reproducible", message)
        for name in ("a.whl", "b.tar.gz", "c.txt"):
            self.assertIn(f"  {name}: ", message)
        self.assertIn(" vs -", message)


if __name__ == "__main__":
    unittest.main()

"""The CI-CLASS shadow mismatch counter (tools/shadow_mismatch.py).

Spec: docs/campaigns/ci-core-analyze-01/lanes/SHADOW-MISMATCH-COUNTER.md.

The shadow lines in these logs are produced by the real classifier
(``tools/pr_class.py`` main, in shadow, on a docs change), so a change to what
the class step prints breaks these tests rather than the counter in
production. The run, jobs and the other log lines are recorded from
Cursor-Governance org-ci run 46858121610 (tests/fixtures/shadow_mismatch).
"""

from __future__ import annotations

import contextlib
import functools
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import pr_class  # noqa: E402
import receipt_reuse  # noqa: E402
import yaml  # noqa: E402
import shadow_mismatch as counter  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "shadow_mismatch"
# The analyze job's display name is the org's required check; it is written
# only in its defining source (tests/workflows/test_required_check_name.py), so
# the recorded jobs.json carries a placeholder filled from that source.
CHECK_PLACEHOLDER = "<required check name>"
REQUIRED_CHECK = yaml.safe_load(
    (ROOT / ".l9" / "org-runtime-contract.yaml").read_text(encoding="utf-8")
)["entrypoint"]["required_check"]["name"]
REPO = "Quantum-L9/Cursor-Governance"
JOB_LOGS = {  # job name -> class-step job id
    "no-bytecode": "no-bytecode",
    REQUIRED_CHECK: "analyze",
    "npm-audit": "npm-audit",
    "gitleaks": "gitleaks",
    "pip-audit": "pip-audit",
    "Biome": "biome",
    "sha-pins": "sha-pins",
    "CodeQL": "codeql",
    "actionlint": "actionlint",
}
VERIFIED = "2026-12-02T10:12:25.1246306Z repository verification: PASS (required; v2; setup + validate + check + test)"
CODEQL_PASS = "2026-12-02T10:17:43.9234152Z - CodeQL (blocking at error / high): pass: 0 new result(s), none at error / high or above"


def _git(root: Path, *args: str) -> str:
    # Throwaway commits: never signed, whatever the developer's git signs.
    command = ["git", "-c", "commit.gpgsign=false", "-C", str(root), *args]
    return subprocess.run(
        command, check=True, capture_output=True, text=True
    ).stdout.strip()


def live_class_step_output(
    job: str, path: str = "docs/note.md", mode: str = "shadow"
) -> str:
    """What the real class step prints for one job on a one-file change."""

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp, "repo")
        root.mkdir()
        _git(root, "init", "-q", "-b", "main")
        _git(root, "config", "user.email", "t@example.invalid")
        _git(root, "config", "user.name", "t")
        (root / "README.md").write_text("# r\n", encoding="utf-8")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "base")
        base = _git(root, "rev-parse", "HEAD")
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# changed\n", encoding="utf-8")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "change")
        head = _git(root, "rev-parse", "HEAD")
        config = Path(tmp, "pr-classes.json")
        config.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-classes/v1",
                    "kill_switch": False,
                    "repositories": {
                        REPO: {
                            "mode": mode,
                            "docs_allowlist": ["docs/**"],
                            "code_docs": [],
                            "test_roots": ["tests/**"],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        event = Path(tmp, "event.json")
        event.write_text(
            json.dumps({"pull_request": {"base": {"sha": base}, "labels": []}}),
            encoding="utf-8",
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            pr_class.main(
                {
                    "PR_CLASS_JOB": job,
                    "REPOSITORY": REPO,
                    "EVENT_NAME": "pull_request",
                    "REVISION": head,
                    "GITHUB_SHA": head,
                    "GITHUB_EVENT_PATH": str(event),
                },
                config=config,
                root=root,
            )
    return "\n".join(
        f"2026-12-02T12:00:00.0000000Z {line}"
        for line in out.getvalue().splitlines()
        if not line.startswith("SUMMARY ")
    )


@functools.cache
def class_step_output(job: str, path: str, mode: str = "shadow") -> str:
    """``live_class_step_output``, run once per (job, path, mode).

    The arguments are its whole input: it builds its own repository, policy,
    event and step environment, and the result is an immutable string. A test
    that changes ``pr_class`` or the process environment calls the live one,
    and so does at least one test per path."""

    return live_class_step_output(job, path, mode)


def recorded_jobs() -> list[dict[str, Any]]:
    jobs = json.loads((FIXTURES / "jobs.json").read_text(encoding="utf-8"))["jobs"]
    for job in jobs:
        if job["name"] == CHECK_PLACEHOLDER:
            job["name"] = REQUIRED_CHECK
    return jobs


def shadow_logs(
    path: str = "docs/note.md",
    verification: str = VERIFIED,
    codeql: str = CODEQL_PASS,
    step: Callable[[str, str], str] = class_step_output,
) -> dict[int, str | None]:
    logs: dict[int, str | None] = {}
    for job in recorded_jobs():
        text = step(JOB_LOGS[job["name"]], path)
        if job["name"] == REQUIRED_CHECK:
            text += "\n" + verification
        if job["name"] == "CodeQL":
            text += "\n" + codeql
        logs[int(job["id"])] = text
    return logs


def recorded_run(**overrides: Any) -> dict[str, Any]:
    run = json.loads((FIXTURES / "run.json").read_text(encoding="utf-8"))
    run.update(overrides)
    return run


class JudgeRunTests(unittest.TestCase):
    def judge(
        self, jobs: list[dict[str, Any]] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        logs = kwargs.pop("logs", None) or shadow_logs(**kwargs)
        return counter.judge_run(recorded_run(), jobs or recorded_jobs(), logs)

    def test_a_clean_docs_run(self) -> None:
        record = self.judge()
        self.assertEqual(
            ("docs", "shadow", "clean", []),
            (record["class"], record["mode"], record["verdict"], record["reasons"]),
        )

    def test_a_failed_full_job_is_a_mismatch(self) -> None:
        jobs = recorded_jobs()
        jobs[3]["conclusion"] = "failure"  # gitleaks
        record = self.judge(jobs)
        self.assertEqual("mismatch", record["verdict"])
        self.assertIn(
            "mismatch: job gitleaks failed in the full run", record["reasons"]
        )

    def test_an_extra_codeql_finding_is_a_mismatch(self) -> None:
        record = self.judge(
            codeql="2026-12-02T10:17:43Z - CodeQL (blocking at error / high): pass: 2 new result(s), none at error / high or above"
        )
        self.assertEqual("mismatch", record["verdict"])
        self.assertIn(
            "mismatch: CodeQL found 2 new result(s) (short skips it)", record["reasons"]
        )

    def test_a_verification_finding_is_a_mismatch(self) -> None:
        record = self.judge(
            verification="2026-12-02T10:12:25Z repository verification: FAIL (command; required; v2)"
        )
        self.assertEqual("mismatch", record["verdict"])
        self.assertIn(
            "mismatch: repository verification FAIL (lean skips it)", record["reasons"]
        )

    def test_an_unreadable_log_is_unknown_never_clean(self) -> None:
        logs = shadow_logs()
        logs[int(recorded_jobs()[0]["id"])] = None
        record = self.judge(logs=logs)
        self.assertEqual("unknown", record["verdict"])
        self.assertIn("unreadable: no-bytecode", record["reasons"])

    def test_a_missing_verdict_line_is_unknown(self) -> None:
        record = self.judge(codeql="")
        self.assertEqual("unknown", record["verdict"])
        self.assertIn("unknown: CodeQL reports no verdict line", record["reasons"])

    def test_a_non_docs_run_is_listed_and_not_counted(self) -> None:
        record = self.judge(path="src/app.py", step=live_class_step_output)
        self.assertEqual(("code", "not_docs"), (record["class"], record["verdict"]))
        counts = counter.tally([{**record, "repository": REPO}])[REPO]
        self.assertEqual((0, 1), (counts["docs"], counts["not_docs"]))

    def test_a_cancelled_run_is_superseded_and_not_counted(self) -> None:
        record = counter.judge_run(
            recorded_run(conclusion="cancelled"), recorded_jobs(), {}
        )
        self.assertEqual("superseded", record["verdict"])

    def test_an_off_run_is_not_shadow(self) -> None:
        logs = {
            int(j["id"]): (FIXTURES / "gitleaks.log").read_text(encoding="utf-8")
            for j in recorded_jobs()
        }
        self.assertEqual(
            "not_shadow",
            counter.judge_run(recorded_run(), recorded_jobs(), logs)["verdict"],
        )

    def test_the_class_line_is_read_as_the_classifier_prints_it(self) -> None:
        record = counter.class_record(live_class_step_output("analyze"))
        assert record is not None
        self.assertEqual(
            {"class": "docs", "mode": "shadow", "lean": "false", "codeql": "full"},
            {k: record[k] for k in ("class", "mode", "lean", "codeql")},
        )
        # #412 adds the would-be line; once the classifier carries it, the
        # counter must read it from the classifier's own output.
        if hasattr(pr_class.Result(), "would_lean"):
            self.assertEqual(
                ("true", "short"), (record["would_lean"], record["would_codeql"])
            )

    def test_the_would_be_line_412_prints_is_read(self) -> None:
        log = (
            "2026-12-02T12:00:00Z CI-CLASS analyze: class=docs reason=all paths allowlisted "
            "mode=shadow lean=false codeql=full codeql-reason=shadow: would be x "
            "decisive-path= path-count=1 path-digest=ab\n"
            "2026-12-02T12:00:00Z CI-CLASS analyze: shadow: would be lean=true codeql=short; ran full"
        )
        record = counter.class_record(log)
        assert record is not None
        self.assertEqual(
            ("true", "short"), (record["would_lean"], record["would_codeql"])
        )


# Recorded from Cursor-Governance org-ci run 46905272656, job analyze
# (CG #1372 at bc65e94b): the class step fell back on an unavailable base.
BASE_UNAVAILABLE_LINE = (
    "2026-12-02T14:01:53.0000000Z CI-CLASS analyze: class=code reason=base "
    "3b01d0c91a93661ea2d2787750bb833b28cf34cb is not in this clone mode=shadow "
    "lean=false codeql=full codeql-reason=base "
    "3b01d0c91a93661ea2d2787750bb833b28cf34cb is not in this clone"
)


def fetch_failed_output(job: str) -> str:
    """What the real class step prints when the base fetch fails."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp, "repo")
        root.mkdir()
        _git(root, "init", "-q", "-b", "main")
        _git(root, "config", "user.email", "t@example.invalid")
        _git(root, "config", "user.name", "t")
        (root / "README.md").write_text("# r\n", encoding="utf-8")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "head")
        head = _git(root, "rev-parse", "HEAD")
        _git(root, "remote", "add", "origin", str(Path(tmp, "gone")))
        config = Path(tmp, "pr-classes.json")
        config.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-classes/v1",
                    "kill_switch": False,
                    "repositories": {
                        REPO: {
                            "mode": "shadow",
                            "docs_allowlist": ["docs/**"],
                            "code_docs": [],
                            "test_roots": ["tests/**"],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        event = Path(tmp, "event.json")
        event.write_text(
            json.dumps({"pull_request": {"base": {"sha": "e" * 40}, "labels": []}}),
            encoding="utf-8",
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            pr_class.main(
                {
                    "PR_CLASS_JOB": job,
                    "REPOSITORY": REPO,
                    "EVENT_NAME": "pull_request",
                    "REVISION": head,
                    "GITHUB_SHA": head,
                    "GITHUB_EVENT_PATH": str(event),
                },
                config=config,
                root=root,
            )
    return "\n".join(
        f"2026-12-02T12:00:00.0000000Z {line}"
        for line in out.getvalue().splitlines()
        if not line.startswith("SUMMARY ")
    )


def analyze_job_id() -> int:
    return next(int(j["id"]) for j in recorded_jobs() if j["name"] == REQUIRED_CHECK)


class FallbackTests(unittest.TestCase):
    """CI-CLASS-BASE-FETCH: an environment fallback is not a mismatch."""

    def judge_with_analyze(self, analyze_log: str) -> dict[str, Any]:
        logs = shadow_logs()
        logs[analyze_job_id()] = analyze_log + "\n" + VERIFIED
        return counter.judge_run(recorded_run(), recorded_jobs(), logs)

    def test_a_recorded_base_unavailable_run_is_a_fallback(self) -> None:
        record = self.judge_with_analyze(BASE_UNAVAILABLE_LINE)
        self.assertEqual("fallback", record["verdict"])
        self.assertEqual(["base-unavailable"], record["fallback"])
        self.assertTrue(
            any(r.startswith("fallback: base-unavailable") for r in record["reasons"])
        )
        self.assertFalse(any(r.startswith("mismatch") for r in record["reasons"]))

    def test_the_real_classifier_s_failed_fetch_is_a_fallback(self) -> None:
        line = fetch_failed_output("analyze")
        self.assertIn("reason=base fetch failed: ", line)
        record = self.judge_with_analyze(line)
        self.assertEqual(
            ("fallback", ["base-fetch-failed"]), (record["verdict"], record["fallback"])
        )

    def test_fallbacks_are_tallied_by_reason_and_never_counted(self) -> None:
        records = [
            {**self.judge_with_analyze(BASE_UNAVAILABLE_LINE), "repository": REPO},
            {
                **self.judge_with_analyze(fetch_failed_output("analyze")),
                "repository": REPO,
            },
            {
                **counter.judge_run(recorded_run(), recorded_jobs(), shadow_logs()),
                "repository": REPO,
            },
        ]
        counts = counter.tally(records)[REPO]
        self.assertEqual(2, counts["fallback"])
        self.assertEqual(
            {"base-unavailable": 1, "base-fetch-failed": 1},
            counts["fallback_by_reason"],
        )
        self.assertEqual(
            (1, 0, 0, 1),
            (counts["clean"], counts["mismatch"], counts["unknown"], counts["docs"]),
        )
        body = counter.render(records, "2026-12-02T15:00:00Z", "", [REPO])
        self.assertIn("base-fetch-failed 1, base-unavailable 1", body)

    def test_a_diff_derived_code_class_is_not_a_fallback(self) -> None:
        self.assertIsNone(
            counter.fallback_reason("src/app.py: not on the docs allowlist")
        )
        self.assertIsNone(counter.fallback_reason("empty diff"))
        self.assertEqual(
            "head-unavailable",
            counter.fallback_reason("head " + "a" * 40 + " is not in this clone"),
        )

    def test_a_v1_snapshot_is_read_again_from_the_logs(self) -> None:
        body = '<!-- l9-shadow-snapshot {"schema": "l9.shadow-mismatch-snapshot/v1", "runs": []} -->'
        self.assertIsNone(counter.snapshot_of(body))
        with self.assertRaises(counter.CounterError):
            counter.snapshot_of(
                '<!-- l9-shadow-snapshot {"schema": "x", "runs": []} -->'
            )


class FakeGitHub:
    """Serves recorded runs and jobs, and the rolling issue."""

    def __init__(self, runs: list[dict[str, Any]], jobs: list[dict[str, Any]]) -> None:
        self.runs = runs
        self.jobs = jobs
        self.issues: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str]] = []

    def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        self.calls.append((method, path))
        if method == "GET" and "/actions/runs?" in path:
            query = urllib.parse.parse_qs(path.split("?", 1)[1])
            event = (
                "merge_group"
                if query.get("event") == ["merge_group"]
                else "pull_request"
            )
            page = int(query.get("page", ["1"])[0])
            per_page = int(query.get("per_page", ["100"])[0])
            batch = [r for r in self.runs if r["event"] == event]
            start = (page - 1) * per_page
            return 200, {"workflow_runs": batch[start : start + per_page]}
        if method == "GET" and path.endswith("/jobs?per_page=100"):
            return 200, {"jobs": self.jobs}
        if method == "GET" and "/issues?" in path:
            return 200, self.issues
        if method == "POST" and path.endswith("/issues"):
            issue = {"number": 5, "body": body["body"], "title": body["title"]}
            self.issues.append(issue)
            return 201, issue
        if method == "PATCH" and "/issues/" in path:
            self.issues[0]["body"] = body["body"]
            return 200, {}
        return 404, None


class BackReadTests(unittest.TestCase):
    """Back-read: runs that happened before the counter are read from their logs."""

    def test_back_read_over_recorded_runs(self) -> None:
        off_run = recorded_run()
        docs_run = recorded_run(id=46858121611, created_at="2026-12-02T12:00:00Z")
        github = FakeGitHub([off_run, docs_run], recorded_jobs())
        off_logs = {
            REQUIRED_CHECK: (FIXTURES / "AnalyzecentralCore.log").read_text(
                encoding="utf-8"
            ),
            "CodeQL": (FIXTURES / "CodeQL.log").read_text(encoding="utf-8"),
        }
        shadow = shadow_logs()
        reads: list[int] = []

        def read_log(repository: str, job: int) -> str | None:
            reads.append(job)
            name = next(j["name"] for j in recorded_jobs() if int(j["id"]) == job)
            if github.calls and f"/runs/{docs_run['id']}/jobs" in github.calls[-1][1]:
                return shadow[job]
            return off_logs.get(
                name, (FIXTURES / "gitleaks.log").read_text(encoding="utf-8")
            )

        result = counter.run(
            github,
            read_log,
            [REPO],
            "2026-12-02T00:00:00Z",
            "bot",
            "2026-12-02T13:00:00Z",
            "RUN",
            write=github,
        )
        self.assertEqual(
            1,
            result["runs"],
            "the off run is read and dropped; the shadow run is recorded",
        )
        self.assertEqual(1, result["counts"][REPO]["clean"])
        body = github.issues[0]["body"]
        self.assertIn(
            "| `Quantum-L9/Cursor-Governance` | 1 | 1 | 1 | **0** | **0** |", body
        )
        self.assertIn(f"[{docs_run['id']}]", body)
        self.assertEqual(
            [docs_run["id"]], [r["run"] for r in counter.snapshot_of(body)["runs"]]
        )

        before = len(reads)
        again = counter.run(
            github,
            read_log,
            [REPO],
            "2026-12-02T00:00:00Z",
            "bot",
            "2026-12-02T14:00:00Z",
            "RUN",
            write=github,
        )
        self.assertEqual(1, again["runs"])
        self.assertEqual(
            len(recorded_jobs()),
            len(reads) - before,
            "only the off run is re-read; a recorded run never is",
        )

    def test_a_malformed_snapshot_fails_closed(self) -> None:
        github = FakeGitHub([], [])
        github.issues = [
            {
                "number": 5,
                "body": counter.ISSUE_MARKER
                + '\n<!-- l9-shadow-snapshot {"schema": "x"} -->',
            }
        ]
        with self.assertRaises(counter.CounterError):
            counter.run(
                github,
                lambda r, j: None,
                [REPO],
                "2026-12-02T00:00:00Z",
                "bot",
                "now",
                "",
                write=github,
            )


# The mechanism at the thresholds it had before the founder lifted them (2026-12-25).
@unittest.mock.patch.object(counter, "EXIT_DOCS", 10)
@unittest.mock.patch.object(counter, "EXIT_HOURS", 48)
class ExitCriterionTests(unittest.TestCase):
    def record(self, n: int, verdict: str, hour: int) -> dict[str, Any]:
        return {
            "run": n,
            "url": "",
            "event": "pull_request",
            "head": "a" * 40,
            "pr": [n],
            "created": f"2026-12-0{2 + hour // 24}T{hour % 24:02d}:00:00Z",
            "class": "docs",
            "mode": "shadow",
            "verdict": verdict,
            "reasons": [],
            "repository": REPO,
        }

    def test_ten_clean_docs_runs_over_48_hours_meet_it(self) -> None:
        records = [self.record(n, "clean", n * 5) for n in range(10)] + [
            self.record(99, "clean", 49)
        ]
        counts = counter.tally(records)[REPO]
        self.assertTrue(counts["exit_met"], counts)

    def test_one_unknown_or_one_mismatch_does_not(self) -> None:
        for verdict in ("unknown", "mismatch"):
            with self.subTest(verdict=verdict):
                records = [self.record(n, "clean", n * 6) for n in range(11)] + [
                    self.record(50, verdict, 10)
                ]
                self.assertFalse(counter.tally(records)[REPO]["exit_met"])

    def test_too_few_runs_or_too_short_a_window_do_not(self) -> None:
        self.assertFalse(
            counter.tally([self.record(n, "clean", n * 10) for n in range(9)])[REPO][
                "exit_met"
            ]
        )
        self.assertFalse(
            counter.tally([self.record(n, "clean", n) for n in range(12)])[REPO][
                "exit_met"
            ]
        )


class EmptyShadowScopeTests(unittest.TestCase):
    """R-16 / backlog B-3: with no repository in shadow the counter must not
    read as a live pass. The Founder lifted EXIT_DOCS/EXIT_HOURS to 0, which
    made ``exit_met`` vacuously true for repositories with no evidence."""

    def test_no_evidence_does_not_meet_the_criterion_at_lifted_thresholds(self) -> None:
        self.assertEqual(0, counter.EXIT_DOCS)
        self.assertEqual(0, counter.EXIT_HOURS)
        self.assertFalse(counter.tally([]).get(REPO, {}).get("exit_met", False))
        folded = {
            REPO: {
                "counts": {"not_docs": 1548, "superseded": 332},
                "fallback_by_reason": {},
                "first": "",
                "last": "",
                "prs": [],
                "recent": [],
                "rules": "x",
                "through": 1,
            }
        }
        counts = counter.tally([], folded)[REPO]
        self.assertEqual(0, counts["docs_prs"])
        self.assertFalse(counts["exit_met"], counts)

    def test_one_clean_docs_pr_meets_it_at_lifted_thresholds(self) -> None:
        record = {
            "run": 1,
            "url": "",
            "event": "pull_request",
            "head": "a" * 40,
            "pr": [7],
            "created": "2026-12-02T00:00:00Z",
            "class": "docs",
            "mode": "shadow",
            "verdict": "clean",
            "reasons": [],
            "repository": REPO,
        }
        self.assertTrue(counter.tally([record])[REPO]["exit_met"])

    def test_render_states_the_empty_scope_and_marks_rows_historical(self) -> None:
        body = counter.render([], "2027-01-02T00:00:00Z", "", [])
        self.assertIn("Shadow scope: none", body)
        self.assertIn("historical evidence carried in the snapshot", body)
        self.assertNotIn("| met |", body)

    def test_render_without_shadow_repositories_keeps_the_live_table(self) -> None:
        body = counter.render([], "2027-01-02T00:00:00Z", "", [REPO])
        self.assertNotIn("Shadow scope: none", body)


class ConfigurationTests(unittest.TestCase):
    def test_the_repositories_are_the_shadow_entries_of_the_one_configuration(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "c.json")
            path.write_text(
                json.dumps(
                    {
                        "kill_switch": False,
                        "repositories": {
                            "a/b": {"mode": "shadow"},
                            "c/d": {"mode": "on"},
                            "e/f": {"mode": "off"},
                        },
                    }
                )
            )
            self.assertEqual(["a/b"], counter.shadow_repositories(path))
            path.write_text(
                json.dumps(
                    {"kill_switch": True, "repositories": {"a/b": {"mode": "shadow"}}}
                )
            )
            self.assertEqual([], counter.shadow_repositories(path))


class ReviewFindingTests(unittest.TestCase):
    """Codex review on #413."""

    def test_a_job_that_did_not_finish_is_unknown_never_clean(self) -> None:
        for conclusion in ("timed_out", "startup_failure", "cancelled", None):
            with self.subTest(conclusion=conclusion):
                jobs = recorded_jobs()
                jobs[5]["conclusion"] = conclusion  # Biome
                record = counter.judge_run(recorded_run(), jobs, shadow_logs())
                self.assertEqual("unknown", record["verdict"], record["reasons"])

    def test_codeql_results_are_a_mismatch_only_where_codeql_would_be_short(
        self,
    ) -> None:
        # A docs change to an analysed-language file: CodeQL would run in full
        # under `on` too, so its results are no lean-versus-full mismatch.
        logs = shadow_logs(
            path="docs/tool.py",
            step=live_class_step_output,
            codeql="2026-12-02T10:17:43Z - CodeQL (blocking at error / high): pass: 2 new result(s), none at error / high or above",
        )
        record = counter.judge_run(recorded_run(), recorded_jobs(), logs)
        self.assertNotIn("mismatch", record["verdict"])

    def test_a_missing_would_be_verdict_is_unknown(self) -> None:
        logs = {
            job: "\n".join(
                line for line in str(text).splitlines() if "would be lean" not in line
            )
            for job, text in shadow_logs().items()
        }
        record = counter.judge_run(recorded_run(), recorded_jobs(), logs)
        self.assertEqual("unknown", record["verdict"])
        self.assertIn(
            "unknown: analyze logs no would-be lean verdict", record["reasons"]
        )

    def test_the_exit_count_is_distinct_pull_requests(self) -> None:
        def record(run: int, event: str, pr: list[int]) -> dict[str, Any]:
            return {
                "run": run,
                "event": event,
                "pr": pr,
                "head": f"{run:040d}",
                "created": f"2026-12-0{2 + run // 24}T{run % 24:02d}:00:00Z",
                "verdict": "clean",
                "repository": REPO,
            }

        records = [record(n, "pull_request", [n]) for n in range(9)]
        records += [record(30, "pull_request", [1]), record(31, "merge_group", [])]
        records += [record(60, "pull_request", [])]
        counts = counter.tally(records)[REPO]
        self.assertEqual((12, 10), (counts["docs"], counts["docs_prs"]))
        self.assertTrue(counts["exit_met"])
        records.append({**record(70, "merge_group", []), "verdict": "mismatch"})
        self.assertFalse(counter.tally(records)[REPO]["exit_met"])


class Response(io.BytesIO):
    def __enter__(self) -> "Response":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


class TransportTests(unittest.TestCase):
    def test_runs_are_paged_filtered_to_org_ci_and_sorted(self) -> None:
        page = [
            {"id": n, "path": counter.WORKFLOW_PATH, "event": "pull_request"}
            for n in range(100, 0, -1)
        ]
        calls: list[str] = []

        def transport(method: str, path: str, body: Any) -> tuple[int, Any]:
            calls.append(path)
            if "event=merge_group" in path:
                return 200, {"workflow_runs": [{"id": 500, "path": "other.yml"}]}
            if path.endswith("&page=1"):
                return 200, {"workflow_runs": page}
            return 200, {"workflow_runs": [{"id": 300, "path": counter.WORKFLOW_PATH}]}

        runs = counter.org_ci_runs(transport, REPO, "2026-12-02T00:00:00Z")
        self.assertEqual(list(range(1, 101)) + [300], [r["id"] for r in runs])
        self.assertTrue(all("created=%3E%3D2026-12-02" in c for c in calls))

    def test_an_api_refusal_fails_the_scan(self) -> None:
        def refuse(method: str, path: str, body: Any) -> tuple[int, Any]:
            return 403, {}

        for call in (
            lambda: counter.org_ci_runs(refuse, REPO, "x"),
            lambda: counter.run_jobs(refuse, REPO, 1),
            lambda: counter.find_issue(refuse, "bot"),
            lambda: counter.publish(refuse, None, "b"),
            lambda: counter.publish(refuse, {"number": 3}, "b"),
        ):
            with self.subTest(call=call):
                with self.assertRaises(counter.CounterError):
                    call()

    def test_the_newest_rolling_issue_across_pages(self) -> None:
        first = [{"number": n, "body": "x"} for n in range(100)]
        first[3] = {"number": 3, "body": counter.ISSUE_MARKER}

        def transport(method: str, path: str, body: Any) -> tuple[int, Any]:
            if path.endswith("&page=1"):
                return 200, first
            return 200, [
                {"number": 9, "body": counter.ISSUE_MARKER},
                {"number": 11, "body": counter.ISSUE_MARKER, "pull_request": {}},
            ]

        self.assertEqual(9, counter.find_issue(transport, "bot")["number"])

    def test_the_log_reader_follows_the_redirect_without_the_token(self) -> None:
        import urllib.error
        from unittest import mock

        sent: list[Any] = []

        class Opener:
            def open(self, request: Any, timeout: int) -> Any:
                sent.append(request)
                raise urllib.error.HTTPError(
                    request.full_url,
                    302,
                    "Found",
                    {"Location": "https://blob.example/log"},
                    None,
                )

        def urlopen(url: Any, timeout: int) -> Response:
            sent.append(url)
            return Response(b"line one\n")

        reader = counter.http_log_reader("secret-token")
        with (
            mock.patch.object(
                counter.urllib.request, "build_opener", return_value=Opener()
            ),
            mock.patch.object(counter.urllib.request, "urlopen", urlopen),
        ):
            self.assertEqual("line one\n", reader(REPO, 7))
        self.assertIn("Bearer secret-token", sent[0].get_header("Authorization"))
        self.assertEqual("https://blob.example/log", sent[1])

    def test_an_unreadable_log_is_none(self) -> None:
        import urllib.error
        from unittest import mock

        class Refuses:
            def open(self, request: Any, timeout: int) -> Any:
                raise urllib.error.HTTPError(
                    request.full_url, 404, "Not Found", {}, None
                )

        class Plain:
            def open(self, request: Any, timeout: int) -> Response:
                return Response(b"direct\n")

        class Insecure:
            def open(self, request: Any, timeout: int) -> Any:
                raise urllib.error.HTTPError(
                    request.full_url, 302, "Found", {"Location": "http://x/log"}, None
                )

        reader = counter.http_log_reader("t")
        for opener, expected in (
            (Refuses(), None),
            (Plain(), "direct\n"),
            (Insecure(), None),
        ):
            with self.subTest(opener=type(opener).__name__):
                with mock.patch.object(
                    counter.urllib.request, "build_opener", return_value=opener
                ):
                    self.assertEqual(expected, reader(REPO, 1))


class CommandLineTests(unittest.TestCase):
    def test_a_bad_since_or_a_missing_token_fails(self) -> None:
        from unittest import mock

        for argv, env in (
            (
                ["run", "--creator", "b", "--since", "yesterday"],
                {"L9_SHADOW_READ_TOKEN": "t", "L9_SHADOW_WRITE_TOKEN": "t"},
            ),
            (["run", "--creator", "b"], {}),
        ):
            with self.subTest(argv=argv):
                with (
                    mock.patch.dict("os.environ", env, clear=True),
                    contextlib.redirect_stdout(io.StringIO()) as out,
                ):
                    self.assertEqual(1, counter.main(argv))
                self.assertIn("::error title=shadow mismatch counter::", out.getvalue())

    def test_a_scan_prints_and_summarises_the_counts(self) -> None:
        from unittest import mock

        github = FakeGitHub([], [])
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp, "summary.md")
            with (
                mock.patch.dict(
                    "os.environ",
                    {
                        "L9_SHADOW_READ_TOKEN": "r",
                        "L9_SHADOW_WRITE_TOKEN": "w",
                        "GITHUB_STEP_SUMMARY": str(summary),
                    },
                    clear=True,
                ),
                mock.patch.object(
                    counter.nightly_apply, "http_transport", return_value=github
                ),
                mock.patch.object(counter, "shadow_repositories", return_value=[REPO]),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                self.assertEqual(
                    0, counter.main(["run", "--creator", "bot[bot]", "--run-url", "U"])
                )
            self.assertIn("CI-CLASS shadow mismatch count: issue #5", out.getvalue())
            self.assertIn("issue #5", summary.read_text(encoding="utf-8"))
        self.assertIn(
            "| `Quantum-L9/Cursor-Governance` | 0 |", github.issues[0]["body"]
        )


WORKFLOW = ROOT / ".github" / "workflows" / "shadow-mismatch.yml"
APP_TOKEN = "actions/create-github-app-token@"


class TokenScopeTests(unittest.TestCase):
    """Two App tokens, each used only where it is needed (auditor note a)."""

    def mints(self) -> dict[str, dict[str, Any]]:
        steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["count"][
            "steps"
        ]
        return {
            str(s["id"]): s
            for s in steps
            if str(s.get("uses", "")).startswith(APP_TOKEN)
        }

    def test_exactly_a_read_mint_and_a_write_mint(self) -> None:
        self.assertEqual({"read-token", "write-token"}, set(self.mints()))

    def test_the_read_token_carries_actions_read_only_and_no_write(self) -> None:
        read = self.mints()["read-token"]["with"]
        permissions = {k: v for k, v in read.items() if k.startswith("permission-")}
        self.assertEqual({"permission-actions": "read"}, permissions)
        self.assertNotIn("write", " ".join(str(v) for v in permissions.values()))
        self.assertEqual(
            "${{ steps.scope.outputs.repositories }}", read["repositories"]
        )

    def test_the_read_token_is_not_minted_for_an_empty_scope(self) -> None:
        # An empty repository list mints a token for the whole installation.
        self.assertEqual(
            "steps.scope.outputs.repositories != ''", self.mints()["read-token"]["if"]
        )

    def test_the_write_token_is_issues_write_on_l9_ci_core_alone(self) -> None:
        write = self.mints()["write-token"]["with"]
        permissions = {k: v for k, v in write.items() if k.startswith("permission-")}
        self.assertEqual({"permission-issues": "write"}, permissions)
        self.assertEqual(["l9-ci-core"], str(write["repositories"]).split(","))
        self.assertNotIn("if", self.mints()["write-token"])

    def test_each_token_reaches_only_its_own_variable(self) -> None:
        steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["count"][
            "steps"
        ]
        env = next(s for s in steps if s.get("name") == "Count and publish")["env"]
        self.assertEqual(
            "${{ steps.read-token.outputs.token }}", env[counter.READ_TOKEN_ENV]
        )
        self.assertEqual(
            "${{ steps.write-token.outputs.token }}", env[counter.WRITE_TOKEN_ENV]
        )
        tokens = [v for v in env.values() if ".outputs.token" in str(v)]
        self.assertEqual(2, len(tokens), "no other step sees a token")

    def test_the_read_path_uses_only_the_read_token_and_the_issue_only_the_write(
        self,
    ) -> None:
        reader = FakeGitHub([recorded_run(id=46858121611)], recorded_jobs())
        writer = FakeGitHub([], [])
        shadow = shadow_logs()
        counter.run(
            counter.read_only(reader),
            lambda repository, job: shadow[job],
            [REPO],
            "2026-12-02T00:00:00Z",
            "bot",
            "2026-12-02T13:00:00Z",
            "RUN",
            write=writer,
        )
        self.assertTrue(reader.calls)
        for method, path in reader.calls:
            self.assertEqual("GET", method)
            self.assertIn("/actions/", path)
        self.assertTrue(writer.calls)
        for _, path in writer.calls:
            self.assertTrue(path.startswith(counter.ISSUES_PREFIX), path)

    def test_the_read_transport_refuses_anything_but_an_actions_get(self) -> None:
        read = counter.read_only(FakeGitHub([], []))
        for method, path in (
            ("POST", f"/repos/{counter.CORE}/issues"),
            ("PATCH", f"/repos/{counter.CORE}/issues/5"),
            ("GET", f"/repos/{counter.CORE}/issues?state=all"),
        ):
            with self.subTest(method=method, path=path):
                with self.assertRaises(counter.CounterError):
                    read(method, path, None)

    def test_main_binds_each_token_to_its_own_prefix(self) -> None:
        from unittest import mock

        bound: list[tuple[str, str]] = []
        logs: list[str] = []
        github = FakeGitHub([], [])

        def transport(token: str, prefix: str) -> Any:
            bound.append((token, prefix))
            return github

        with (
            mock.patch.dict(
                "os.environ",
                {counter.READ_TOKEN_ENV: "R", counter.WRITE_TOKEN_ENV: "W"},
                clear=True,
            ),
            mock.patch.object(counter.nightly_apply, "http_transport", transport),
            mock.patch.object(
                counter,
                "http_log_reader",
                lambda t: logs.append(t) or (lambda r, j: None),
            ),
            mock.patch.object(counter, "shadow_repositories", return_value=[REPO]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(0, counter.main(["run", "--creator", "bot[bot]"]))
        self.assertEqual(
            {("R", counter.READ_PREFIX), ("W", counter.ISSUES_PREFIX)}, set(bound)
        )
        self.assertEqual(["R"], logs, "logs are read with the read token only")
        self.assertEqual(f"/repos/{counter.CORE}/issues", counter.ISSUES_PREFIX)

    def test_a_missing_read_token_fails_red_never_a_silent_zero(self) -> None:
        from unittest import mock

        for repositories, expected in (([REPO], 1), ([], 0)):
            with self.subTest(repositories=repositories):
                with (
                    mock.patch.dict(
                        "os.environ", {counter.WRITE_TOKEN_ENV: "W"}, clear=True
                    ),
                    mock.patch.object(
                        counter.nightly_apply,
                        "http_transport",
                        return_value=FakeGitHub([], []),
                    ),
                    mock.patch.object(
                        counter, "shadow_repositories", return_value=repositories
                    ),
                    contextlib.redirect_stdout(io.StringIO()) as out,
                ):
                    self.assertEqual(expected, counter.main(["run", "--creator", "b"]))
                if expected:
                    self.assertIn(counter.READ_TOKEN_ENV, out.getvalue())


class Scripted:
    """A transport that answers from a script of (status, body), recording calls."""

    def __init__(self, answers: list[tuple[int, Any]]) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        self.calls.append((method, path))
        return self.answers.pop(0)


JOBS_PATH = f"/repos/{REPO}/actions/runs/46868392134/jobs?per_page=100"


class RetryTests(unittest.TestCase):
    """SHADOW-COUNTER-RETRY: run 46885940656 failed on one GitHub 502."""

    def setUp(self) -> None:
        self.slept: list[float] = []

    def transport(self, answers: list[tuple[int, Any]]) -> tuple[Scripted, Any]:
        scripted = Scripted(answers)
        return scripted, counter.read_only(
            counter.retrying(scripted, sleep=self.slept.append)
        )

    def test_a_502_then_a_200_succeeds(self) -> None:
        scripted, read = self.transport([(502, None), (200, {"jobs": []})])
        self.assertEqual([], counter.run_jobs(read, REPO, 46868392134))
        self.assertEqual(2, len(scripted.calls))
        self.assertEqual([2], self.slept)

    def test_each_transient_status_and_a_reset_is_retried(self) -> None:
        for status in (0, 502, 503, 504):
            with self.subTest(status=status):
                self.slept.clear()
                scripted, read = self.transport([(status, None), (200, {"jobs": []})])
                self.assertEqual([], counter.run_jobs(read, REPO, 1))
                self.assertEqual(2, len(scripted.calls))

    def test_three_502s_fail_red_naming_the_run_and_the_status(self) -> None:
        scripted, read = self.transport([(502, None)] * 3)
        with self.assertRaises(counter.CounterError) as caught:
            counter.run_jobs(read, REPO, 46868392134)
        self.assertEqual(
            f"cannot list the jobs of {REPO} run 46868392134 (HTTP 502)",
            str(caught.exception),
        )
        self.assertEqual(3, len(scripted.calls))
        self.assertEqual([2, 4], self.slept)

    def test_a_4xx_fails_at_once_without_a_retry(self) -> None:
        for status in (401, 403, 404, 422):
            with self.subTest(status=status):
                self.slept.clear()
                scripted, read = self.transport([(status, None)])
                with self.assertRaises(counter.CounterError) as caught:
                    counter.run_jobs(read, REPO, 7)
                self.assertIn(f"(HTTP {status})", str(caught.exception))
                self.assertEqual(1, len(scripted.calls))
                self.assertEqual([], self.slept)

    def test_a_run_whose_jobs_cannot_be_read_fails_the_count_not_zero(self) -> None:
        github = FakeGitHub([recorded_run(id=46868392134)], recorded_jobs())

        def flaky(method: str, path: str, body: Any) -> tuple[int, Any]:
            if path.endswith("/jobs?per_page=100"):
                return 502, None
            return github(method, path, body)

        with self.assertRaises(counter.CounterError):
            counter.run(
                counter.read_only(counter.retrying(flaky, sleep=self.slept.append)),
                lambda repository, job: None,
                [REPO],
                "2026-12-02T00:00:00Z",
                "bot",
                "2026-12-02T13:00:00Z",
                "RUN",
                write=github,
            )
        self.assertEqual([], github.issues, "nothing is published on a failed count")

    def test_writes_are_never_retried(self) -> None:
        scripted = Scripted([(502, None)])
        write = counter.retrying(scripted, sleep=self.slept.append)
        self.assertEqual(502, write("POST", counter.ISSUES_PREFIX, {"b": 1})[0])
        self.assertEqual(1, len(scripted.calls))
        self.assertEqual([], self.slept)

    def test_main_reads_and_writes_through_the_retry(self) -> None:
        from unittest import mock

        answers = {"read": [(502, None)], "write": [(503, None)]}
        github = FakeGitHub([], [])

        def transport(token: str, prefix: str) -> Any:
            side = "read" if prefix == counter.READ_PREFIX else "write"

            def call(method: str, path: str, body: Any) -> tuple[int, Any]:
                if method == "GET" and answers[side]:
                    return answers[side].pop(0)
                return github(method, path, body)

            return call

        with (
            mock.patch.dict(
                "os.environ",
                {counter.READ_TOKEN_ENV: "R", counter.WRITE_TOKEN_ENV: "W"},
                clear=True,
            ),
            mock.patch.object(counter.nightly_apply, "http_transport", transport),
            mock.patch.object(counter.time, "sleep", self.slept.append),
            mock.patch.object(counter, "shadow_repositories", return_value=[REPO]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(0, counter.main(["run", "--creator", "bot[bot]"]))
        self.assertEqual({"read": [], "write": []}, answers)
        self.assertEqual([2, 2], self.slept)

    def test_the_log_reader_retries_a_transient_failure(self) -> None:
        import urllib.error
        from unittest import mock

        class Flaky:
            def __init__(self, failures: list[BaseException]) -> None:
                self.failures = failures
                self.calls = 0

            def open(self, request: Any, timeout: int) -> Any:
                self.calls += 1
                if self.failures:
                    raise self.failures.pop(0)
                return Response(b"log\n")

        def gateway() -> urllib.error.HTTPError:
            return urllib.error.HTTPError("u", 502, "Bad Gateway", {}, None)

        for failures, expected, calls, slept in (
            ([gateway()], "log\n", 2, [2]),
            ([ConnectionResetError("reset")], "log\n", 2, [2]),
            ([gateway(), gateway(), gateway()], None, 3, [2, 4]),
            ([urllib.error.HTTPError("u", 403, "Forbidden", {}, None)], None, 1, []),
        ):
            with self.subTest(failures=[type(f).__name__ for f in failures]):
                slept_now: list[float] = []
                opener = Flaky(list(failures))
                reader = counter.http_log_reader("t", sleep=slept_now.append)
                with mock.patch.object(
                    counter.urllib.request, "build_opener", return_value=opener
                ):
                    self.assertEqual(expected, reader(REPO, 1))
                self.assertEqual(calls, opener.calls)
                self.assertEqual(slept, slept_now)

    def test_the_redirected_storage_read_is_retried_too(self) -> None:
        import urllib.error
        from unittest import mock

        class Redirects:
            def open(self, request: Any, timeout: int) -> Any:
                raise urllib.error.HTTPError(
                    request.full_url, 302, "Found", {"Location": "https://b/log"}, None
                )

        storage = [urllib.error.HTTPError("u", 503, "Unavailable", {}, None)]

        def urlopen(url: Any, timeout: int) -> Response:
            if storage:
                raise storage.pop(0)
            return Response(b"stored\n")

        reader = counter.http_log_reader("t", sleep=self.slept.append)
        with (
            mock.patch.object(
                counter.urllib.request, "build_opener", return_value=Redirects()
            ),
            mock.patch.object(counter.urllib.request, "urlopen", urlopen),
        ):
            self.assertEqual("stored\n", reader(REPO, 1))
        self.assertEqual([2], self.slept)


class ActionsGuardTests(unittest.TestCase):
    """The read guard checks path segments, not a substring (auditor note)."""

    def test_actions_paths_pass_and_look_alikes_do_not(self) -> None:
        read = counter.read_only(Scripted([(200, {})] * 3))
        for path in (
            f"/repos/{REPO}/actions/runs?per_page=100",
            f"/repos/{REPO}/actions/runs/1/jobs?per_page=100",
            f"/repos/{REPO}/actions/jobs/2/logs",
        ):
            with self.subTest(path=path):
                self.assertEqual(200, read("GET", path, None)[0])
        for path in (
            f"/repos/{counter.CORE}/issues?q=/actions/",
            f"/repos/{counter.CORE}/issues/actions/runs",
            "/orgs/Quantum-L9/actions/runners",
            f"/repos/{REPO}/actions",
            f"/repos/{REPO}/actions/../issues",
            "/repos//x/actions/runs",
            "/repos/Quantum-L9/x/y/actions/runs",
        ):
            with self.subTest(path=path):
                with self.assertRaises(counter.CounterError):
                    read("GET", path, None)


class RenderBoundTests(unittest.TestCase):
    def test_a_long_run_list_is_cut_and_the_snapshot_kept(self) -> None:
        records = [
            {
                "run": n,
                "url": f"https://github.com/{REPO}/actions/runs/{46858121610 + n}",
                "event": "pull_request",
                "head": "a" * 40,
                "pr": [n],
                "created": "2026-12-02T12:00:00Z",
                "class": "docs",
                "mode": "shadow",
                "verdict": "clean",
                "reasons": [],
                "repository": REPO,
            }
            for n in range(170)
        ]
        body = counter.render(records, "now", "U", [REPO])
        self.assertLessEqual(len(body), counter.ISSUE_BODY_LIMIT)
        self.assertIn("Run list truncated", body)
        self.assertEqual(170, len(counter.snapshot_of(body)["runs"]))


def retained_record(
    run: int,
    created: str,
    verdict: str = "clean",
    pr: list[int] | None = None,
    event: str = "pull_request",
    repository: str = REPO,
) -> dict[str, Any]:
    return {
        "run": run,
        "url": f"https://github.com/{repository}/actions/runs/{run}",
        "event": event,
        "head": f"{run:040x}",
        "pr": [run] if pr is None else pr,
        "created": created,
        "class": "docs" if verdict in ("clean", "mismatch", "unknown") else "code",
        "mode": "shadow",
        "verdict": verdict,
        "reasons": [] if verdict == "clean" else [f"{verdict}: fixture"],
        "repository": repository,
    } | ({"fallback": ["base-unavailable"]} if verdict == "fallback" else {})


def thousand_records() -> list[dict[str, Any]]:
    """1,000 runs over 100 days, every verdict, PRs re-run and straddling days."""
    verdicts = ("clean", "clean", "not_docs", "superseded", "fallback", "clean")
    start = datetime(2026, 8, 26, tzinfo=timezone.utc)
    return [
        retained_record(
            46_000_000_000 + n,
            (start + timedelta(hours=2.4 * n)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            verdicts[n % len(verdicts)],
            pr=[n // 3],
            event="merge_group" if n % 7 == 0 else "pull_request",
            repository=REPO if n % 2 else "Quantum-L9/l9-ci-core",
        )
        for n in range(1000)
    ]


def snapshot_issue(snapshot: dict[str, Any]) -> dict[str, Any]:
    tail = f"<!-- l9-shadow-snapshot {json.dumps(snapshot, sort_keys=True)} -->"
    return {"number": 5, "body": counter.ISSUE_MARKER + "\n" + tail}


class RetentionFoldTests(unittest.TestCase):
    """CORE-SHADOW: the snapshot (v3 on, now v4) folds old runs and keeps every count."""

    NOW = "2026-12-04T12:00:00Z"

    def test_retention_is_its_own_constant_and_outlasts_a_rescan(self) -> None:
        self.assertEqual("l9.shadow-mismatch-snapshot/v4", counter.SNAPSHOT_SCHEMA)
        self.assertNotEqual(counter.EXIT_HOURS, counter.RETAIN_DAYS * 24)
        self.assertGreater(
            timedelta(days=counter.RETAIN_DAYS), counter.OVERLAP + timedelta(hours=6)
        )

    def test_a_thousand_records_fit_and_tally_as_the_full_history(self) -> None:
        records = thousand_records()
        with self.assertRaises(counter.CounterError):
            counter.render(records, self.NOW, "U", [REPO])  # unbounded: too big
        github = FakeGitHub([], [])
        github.issues = [
            snapshot_issue(
                {
                    "schema": counter.SNAPSHOT_SCHEMA,
                    "scanned": self.NOW,
                    "runs": records,
                    "folded": {},
                }
            )
        ]
        result = counter.run(
            github,
            lambda r, j: None,
            [REPO],
            "2026-08-01T00:00:00Z",
            "bot",
            self.NOW,
            "U",
            write=github,
        )
        body = github.issues[0]["body"]
        self.assertLessEqual(len(body), counter.ISSUE_BODY_LIMIT)
        snapshot = counter.snapshot_of(body)
        self.assertEqual(counter.SNAPSHOT_SCHEMA, snapshot["schema"])
        self.assertLess(len(snapshot["runs"]), 100)
        self.assertEqual(counter.tally(records), result["counts"])
        self.assertEqual(
            counter.tally(records),
            counter.tally(snapshot["runs"], snapshot["folded"]),
        )
        self.assertEqual(1000, result["runs"])
        self.assertIn("folded into the snapshot", body)
        lines = body.splitlines()
        separator = next(i for i, line in enumerate(lines) if line.startswith("|---|"))
        self.assertTrue(
            lines[separator + 1].startswith("| `Quantum-L9/"),
            "the folding notice must not split the repository table",
        )
        self.assertLess(
            separator,
            lines.index(next(line for line in lines if "folded into" in line)),
        )

    def test_a_pr_straddling_the_fold_counts_once(self) -> None:
        old, new = "2026-11-20T10:00:00Z", "2026-12-04T10:00:00Z"
        records = [
            retained_record(1, old, pr=[7]),
            retained_record(2, new, pr=[7]),  # PR 7 straddles the fold
            retained_record(3, old, pr=[8]),  # PR 8 is folded only
            retained_record(4, old, pr=[8]),  # a re-run of PR 8
            retained_record(5, old, "mismatch", pr=[9]),
            retained_record(6, new, "fallback", pr=[9]),
            retained_record(7, old, "clean", pr=[10], event="merge_group"),
        ]
        folded, window = counter.fold({}, records, self.NOW)
        self.assertEqual([2, 6], [r["run"] for r in window])
        full = counter.tally(records)
        self.assertEqual(full, counter.tally(window, folded))
        self.assertEqual(2, full[REPO]["docs_prs"])
        self.assertEqual("2026-11-20T10:00:00Z", full[REPO]["first"])
        # Folding again, from a folded state, changes nothing either.
        again, rest = counter.fold(
            json.loads(json.dumps(folded)), window, "2026-12-09T12:00:00Z"
        )
        self.assertEqual([], rest)
        self.assertEqual(full, counter.tally(rest, again))

    def test_a_re_run_attempt_of_a_folded_run_is_not_counted_again(self) -> None:
        run_id = 46858121611
        old = retained_record(run_id, "2026-11-20T10:00:00Z")
        folded, window = counter.fold({}, [old], self.NOW)
        self.assertEqual(([], run_id), (window, folded[REPO]["through"]))
        rerun = recorded_run(
            id=run_id, run_attempt=2, created_at="2026-11-20T10:00:00Z"
        )
        github = FakeGitHub([rerun], recorded_jobs())
        github.issues = [
            snapshot_issue(
                {
                    "schema": counter.SNAPSHOT_SCHEMA,
                    "scanned": "2026-12-04T06:00:00Z",
                    "runs": window,
                    "folded": folded,
                }
            )
        ]
        reads: list[int] = []

        def read_log(repository: str, job: int) -> str | None:
            reads.append(job)
            return shadow_logs()[job]

        result = counter.run(
            github,
            read_log,
            [REPO],
            "2026-08-01T00:00:00Z",
            "bot",
            self.NOW,
            "U",
            write=github,
        )
        self.assertEqual([], reads, "a folded run id is never read again")
        self.assertEqual(counter.tally([old]), result["counts"])
        self.assertEqual(1, result["runs"])

    def test_a_v2_snapshot_is_read_again_from_the_logs(self) -> None:
        # Superseded by v4 (VELOCITY-SHADOW): a v2 snapshot's runs were judged
        # without the post-#422 CodeQL verdict line, so none is kept.
        records = [retained_record(1, "2026-12-04T10:00:00Z")]
        v2 = {
            "schema": "l9.shadow-mismatch-snapshot/v2",
            "scanned": "s",
            "runs": records,
        }
        tail = f"<!-- l9-shadow-snapshot {json.dumps(v2)} -->"
        self.assertIsNone(counter.snapshot_of(tail))

    def test_a_malformed_aggregate_fails_closed(self) -> None:
        for folded in ({REPO: {"counts": {"clean": -1}}}, [], {REPO: None}):
            snapshot = {"schema": counter.SNAPSHOT_SCHEMA, "runs": [], "folded": folded}
            body = f"<!-- l9-shadow-snapshot {json.dumps(snapshot)} -->"
            with self.subTest(folded=folded), self.assertRaises(counter.CounterError):
                counter.snapshot_of(body)


class FitFoldTests(unittest.TestCase):
    """CORE-SHADOW: past RETAIN_DAYS, the window is cut to fit, never inside OVERLAP."""

    NOW = "2026-12-04T12:00:00Z"

    def records(self, count: int, minutes: int) -> list[dict[str, Any]]:
        end = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
        return [
            retained_record(
                48_000_000_000 + n,
                (end - timedelta(minutes=minutes * (count - n))).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                ("clean", "not_docs", "unknown")[n % 3],
                pr=[n // 2],
            )
            for n in range(count)
        ]

    def test_a_run_inside_the_overlap_folds_by_exact_id_never_the_watermark(
        self,
    ) -> None:
        records = self.records(430, 10)  # three days at the live rate
        folded, window = counter.fold({}, records, self.NOW)
        body, detail, folded, window = counter.bounded(
            folded, window, self.NOW, "U", [REPO]
        )
        self.assertLessEqual(len(body), counter.ISSUE_BODY_LIMIT)
        floor = (
            datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc) - counter.OVERLAP
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertLess(len(window), len(records))
        self.assertEqual(counter.tally(records), counter.tally(window, folded))
        # Every run survives: in the window, folded by exact id inside the
        # overlap, or under the contiguous ``through`` watermark.
        recent = {pair[0] for pair in folded[REPO]["recent"]}
        through = folded[REPO]["through"]
        accounted = (
            {r["run"] for r in window}
            | recent
            | {r["run"] for r in records if r["run"] <= through}
        )
        self.assertEqual({r["run"] for r in records}, accounted)
        # The watermark never reaches a run created inside the overlap; those
        # fold by exact id, so the watermark cannot hide a run still to read.
        self.assertTrue(
            all(r["run"] > through for r in records if r["created"] >= floor),
            "the through watermark must stay below every in-overlap run",
        )
        self.assertFalse(recent & {r["run"] for r in records if r["run"] <= through})

    def test_a_day_inside_the_overlap_folds_by_exact_id_and_never_drops(self) -> None:
        records = self.records(400, 2)  # 400 runs in the last 13.3 hours
        body, detail, folded, window = counter.bounded(
            {}, records, self.NOW, "U", [REPO]
        )
        self.assertLessEqual(len(body), counter.ISSUE_BODY_LIMIT)
        self.assertLess(len(window), len(records))
        # Every run survives, either in the window or named exactly in the
        # aggregate (a run inside OVERLAP goes to ``recent``, never a watermark
        # that could hide another run): the tally stays exact and nothing drops.
        self.assertEqual(counter.tally(records), counter.tally(window, folded))
        accounted = {r["run"] for r in window} | {
            pair[0] for pair in folded[REPO]["recent"]
        }
        self.assertEqual({r["run"] for r in records}, accounted)
        self.assertEqual(0, folded[REPO]["through"])
        # The durable detail names every run's url and reasons, so nothing is
        # dropped from the evidence even though the window was cut.
        self.assertIn(records[0]["url"], detail)
        self.assertIn("unknown: fixture", detail)


def live_rate_records(days: int = 7) -> list[dict[str, Any]]:
    """Runs at the live rate: issue #421's v1 snapshot (scanned 2026-12-03T12:55:54Z)
    holds 155 runs created 2026-12-02T03:55:59Z..2026-12-03T05:55:16Z, one run
    about every 10 minutes across Cursor-Governance and l9-ci-core."""
    verdicts = ("not_docs", "not_docs", "superseded", "unknown", "clean", "not_docs")
    end = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    count = days * 24 * 6
    return [
        retained_record(
            47_000_000_000 + n,
            (end - timedelta(minutes=10 * (count - n))).strftime("%Y-%m-%dT%H:%M:%SZ"),
            verdicts[n % len(verdicts)],
            pr=[1400 + n // 4],
            repository=REPO if n % 3 else "Quantum-L9/l9-ci-core",
        )
        for n in range(count)
    ]


class AuditLiveRateFitsTests(unittest.TestCase):
    """Audit #428 (CORE-SHADOW, auditor-2): the bound must hold at the live rate.

    The lane's known-good is that the snapshot renders under ISSUE_BODY_LIMIT and
    S09 is the counter running on schedule. RETAIN_DAYS bounds the window by age
    only, so at the observed ~143 runs/day the retained window alone outgrows
    one issue body and run() raises CounterError, as at #420's head.
    """

    NOW = "2026-12-04T12:00:00Z"

    def test_a_week_at_the_live_rate_fits_and_tallies_as_the_full_history(
        self,
    ) -> None:
        records = live_rate_records()
        github = FakeGitHub([], [])
        github.issues = [
            snapshot_issue(
                {
                    "schema": counter.SNAPSHOT_SCHEMA,
                    "scanned": self.NOW,
                    "runs": records,
                    "folded": {},
                }
            )
        ]
        try:
            result = counter.run(
                github,
                lambda r, j: None,
                [REPO, "Quantum-L9/l9-ci-core"],
                "2026-08-01T00:00:00Z",
                "bot",
                self.NOW,
                "U",
                write=github,
            )
        except counter.CounterError as error:
            self.fail(f"the live rate overflows the snapshot: {error}")
        body = github.issues[0]["body"]
        self.assertLessEqual(len(body), counter.ISSUE_BODY_LIMIT)
        snapshot = counter.snapshot_of(body)
        self.assertEqual(
            counter.tally(records),
            counter.tally(snapshot["runs"], snapshot["folded"]),
        )
        self.assertEqual(len(records), result["runs"])


def current_per_run_encoding_size() -> int:
    """One run in the pre-compaction snapshot encoding: the overflow record
    count is derived from this and ``ISSUE_BODY_LIMIT``."""
    record = retained_record(46_000_000_000, "2026-12-04T00:00:00Z", "unknown")
    return len(json.dumps(record, sort_keys=True))


def one_day_records(count: int) -> list[dict[str, Any]]:
    """``count`` runs spread over the day ending at the scan, every verdict."""
    verdicts = ("clean", "unknown", "not_docs", "mismatch", "clean", "fallback")
    end = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    step = max(1, 86400 // count)
    return [
        retained_record(
            46_000_000_000 + n,
            (end - timedelta(seconds=step * (count - n))).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            verdicts[n % len(verdicts)],
            pr=[n // 3],
        )
        for n in range(count)
    ]


def listed_run(base: dict[str, Any], run_id: int, created: str) -> dict[str, Any]:
    run = dict(base)
    run["id"] = run_id
    run["head_sha"] = f"{run_id:040x}"
    run["created_at"] = created
    run["html_url"] = f"https://github.com/{REPO}/actions/runs/{run_id}"
    return run


class OverflowAndResumeTests(unittest.TestCase):
    """The audit's overflow volume: nothing is dropped and the scan point moves."""

    NOW = "2026-12-04T12:00:00Z"

    def overflow_count(self) -> int:
        return counter.ISSUE_BODY_LIMIT // current_per_run_encoding_size() + 1

    def test_a_day_of_runs_at_three_times_the_overflow_count_posts_exactly(
        self,
    ) -> None:
        records = one_day_records(3 * self.overflow_count())
        github = FakeGitHub([], [])
        github.issues = [
            snapshot_issue(
                {
                    "schema": counter.SNAPSHOT_SCHEMA,
                    "scanned": self.NOW,
                    "runs": records,
                    "folded": {},
                }
            )
        ]
        result = counter.run(
            github,
            lambda repository, job: None,
            [REPO],
            "2026-08-01T00:00:00Z",
            "bot",
            self.NOW,
            "U",
            write=github,
        )
        body = github.issues[0]["body"]
        self.assertLessEqual(len(body), counter.ISSUE_BODY_LIMIT)
        self.assertEqual(counter.tally(records), result["counts"])
        self.assertEqual(len(records), result["runs"])
        snapshot = counter.snapshot_of(body)
        self.assertEqual(
            counter.tally(records),
            counter.tally(snapshot["runs"], snapshot["folded"]),
        )

    def test_a_run_at_overflow_volume_posts_and_the_next_run_does_not_reread(
        self,
    ) -> None:
        count = 3 * self.overflow_count()
        base = recorded_run()
        runs = [
            listed_run(base, 46_000_000_000 + n, "2026-12-04T00:00:00Z")
            for n in range(count)
        ]
        github = FakeGitHub(runs, recorded_jobs())
        shadow = shadow_logs()
        reads: list[int] = []

        def read_log(repository: str, job: int) -> str | None:
            reads.append(job)
            return shadow[job]

        result = counter.run(
            counter.read_only(github),
            read_log,
            [REPO],
            "2026-08-01T00:00:00Z",
            "bot",
            self.NOW,
            "U",
            write=github,
        )
        self.assertEqual(count, result["runs"])
        self.assertGreater(len(reads), 0, "the first run reads every run once")
        reads.clear()
        again = FakeGitHub(runs, recorded_jobs())
        again.issues = [github.issues[0]]
        counter.run(
            counter.read_only(again),
            read_log,
            [REPO],
            "2026-08-01T00:00:00Z",
            "bot",
            "2026-12-04T13:00:00Z",
            "U",
            write=again,
        )
        self.assertEqual([], reads, "a posted window is never read again")

    def test_a_current_snapshot_loads(self) -> None:
        records = [retained_record(1, "2026-12-04T10:00:00Z", "unknown")]
        folded, window = counter.fold({}, records, self.NOW)
        v3 = {
            "schema": counter.SNAPSHOT_SCHEMA,
            "scanned": "s",
            "runs": window,
            "folded": folded,
        }
        data = counter.snapshot_of(f"<!-- l9-shadow-snapshot {json.dumps(v3)} -->")
        self.assertEqual(window, data["runs"])
        self.assertEqual(folded, data["folded"])
        # The compact encoding render writes round-trips through snapshot_of.
        body = counter.render(records, "s", "U", [REPO])
        self.assertEqual(records, counter.snapshot_of(body)["runs"])

    def test_overflow_keeps_each_verdicts_reasons_in_the_named_durable_place(
        self,
    ) -> None:
        records = one_day_records(3 * self.overflow_count())
        self.assertGreater(len(records), 400)
        body, detail, folded, window = counter.bounded(
            {}, records, self.NOW, "U", [REPO]
        )
        self.assertLessEqual(len(body), counter.ISSUE_BODY_LIMIT)
        self.assertIn("job summary", body, "the body names the durable place")
        self.assertEqual(counter.tally(records), counter.tally(window, folded))
        for verdict in ("mismatch", "unknown", "fallback"):
            self.assertIn(f"{verdict}: fixture", detail, verdict)
        for record in records:
            self.assertIn(record["url"], detail)


class FullReportFailWrite:
    """Serves the rolling issue; one full-report post fails, the checkpoint holds."""

    def __init__(self, issue: dict[str, Any] | None = None) -> None:
        self.issues = [issue] if issue is not None else []
        self.fail_full_report = True
        self.calls: list[tuple[str, str]] = []

    def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        self.calls.append((method, path))
        if method == "GET" and "/issues?" in path:
            return 200, self.issues
        if method == "POST" and path.endswith("/issues"):
            issue = {"number": 5, "body": body["body"], "title": body["title"]}
            self.issues.append(issue)
            return 201, issue
        if method == "PATCH" and "/issues/" in path:
            if self.fail_full_report and "- Scanned: " in str(body["body"]):
                self.fail_full_report = False
                return 502, None
            self.issues[0]["body"] = body["body"]
            return 200, {}
        return 404, None


class CheckpointTests(unittest.TestCase):
    """The scan point is checkpointed before the full report, so a failed
    full-report post does not make the next run re-read the same job logs."""

    NOW = "2026-12-04T12:00:00Z"

    def test_a_failed_full_report_post_does_not_reread_the_runs(self) -> None:
        run_id = 46_000_000_000
        runs = [listed_run(recorded_run(), run_id, "2026-12-04T00:00:00Z")]
        shadow = shadow_logs()
        reads: list[int] = []

        def read_log(repository: str, job: int) -> str | None:
            reads.append(job)
            return shadow[job]

        initial = snapshot_issue(
            {
                "schema": counter.SNAPSHOT_SCHEMA,
                "scanned": "2026-12-03T12:00:00Z",
                "runs": [],
                "folded": {},
            }
        )
        write = FullReportFailWrite(initial)
        with self.assertRaises(counter.CounterError):
            counter.run(
                counter.read_only(FakeGitHub(runs, recorded_jobs())),
                read_log,
                [REPO],
                "2026-08-01T00:00:00Z",
                "bot",
                self.NOW,
                "U",
                write=write,
            )
        self.assertGreater(len(reads), 0, "the first run reads the run's logs")
        # The full-report post failed, but the checkpoint is already durable.
        snapshot = counter.snapshot_of(write.issues[0]["body"])
        self.assertEqual([run_id], [r["run"] for r in snapshot["runs"]])
        reads.clear()
        counter.run(
            counter.read_only(FakeGitHub(runs, recorded_jobs())),
            read_log,
            [REPO],
            "2026-08-01T00:00:00Z",
            "bot",
            "2026-12-04T13:00:00Z",
            "U",
            write=write,
        )
        self.assertEqual([], reads, "a run already read is never read again")


class CiFr01AuditRecoveryEvidenceTests(unittest.TestCase):
    """CI-FR01 re-audit of #466 (REAUDIT-466), finding F1: a run read for the
    first time on a recovery scan is folded by ``RETAIN_DAYS`` before
    ``bounded`` builds the job-summary run table, so its url and reasons are
    written nowhere.

    The scenario is the incident this lane fixes: the last posted scan is six
    days old (issue #421 was last updated 2026-12-03), so ``run`` re-reads from
    ``scanned - OVERLAP`` and ``fold`` immediately folds every newly read run
    older than ``RETAIN_DAYS`` (3) into a count-only aggregate. ``bounded``
    computes ``detail`` from the window that is left, so those runs appear in
    neither the issue body, the snapshot runs nor the job summary, while the
    overflow note claims "the job summary lists every run this scan read with
    its url and reasons".

    Criteria: AC-TASK-001 ("no evidence dropped") and AC-TASK-001-AUDIT ("no
    run's evidence may be dropped ... render() must not claim ... unless that
    is true"). Auditor-contributed; do not weaken or skip.
    """

    NOW = "2026-12-09T12:00:00Z"
    SCANNED = "2026-12-03T12:00:00Z"
    FRESH = 47_000_000_000
    CASES = (
        (
            "mismatch",
            {
                "verification": "2026-12-05T06:00:00Z repository verification: "
                "FAIL (command; required; v2)"
            },
            "mismatch: repository verification FAIL (lean skips it)",
        ),
        (
            "unknown",
            {"codeql": ""},
            "unknown: CodeQL reports no verdict line",
        ),
    )

    def overflowing_window(self) -> list[dict[str, Any]]:
        """More than 400 runs inside the last day: they stay in the window and
        overflow one issue body, as in the audit's overflow volume."""
        count = 3 * (counter.ISSUE_BODY_LIMIT // current_per_run_encoding_size() + 1)
        end = datetime(2026, 12, 9, 11, 0, tzinfo=timezone.utc)
        step = 86400 // count
        verdicts = ("clean", "unknown", "not_docs", "mismatch", "clean", "fallback")
        return [
            retained_record(
                46_000_000_000 + n,
                (end - timedelta(seconds=step * (count - n))).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                verdicts[n % len(verdicts)],
                pr=[n // 3],
            )
            for n in range(count)
        ]

    def recover(
        self, previous_runs: list[dict[str, Any]], logs: dict[int, str | None]
    ) -> tuple[dict[str, Any], str]:
        runs = [listed_run(recorded_run(), self.FRESH, "2026-12-05T06:00:00Z")]
        github = FakeGitHub(runs, recorded_jobs())
        github.issues = [
            snapshot_issue(
                {
                    "schema": counter.SNAPSHOT_SCHEMA,
                    "scanned": self.SCANNED,
                    "runs": previous_runs,
                    "folded": {},
                }
            )
        ]
        result = counter.run(
            counter.read_only(github),
            lambda repository, job: logs[job],
            [REPO],
            "2026-08-01T00:00:00Z",
            "bot",
            self.NOW,
            "U",
            write=github,
        )
        return result, github.issues[0]["body"]

    def test_a_run_first_read_on_recovery_keeps_url_and_reasons(self) -> None:
        url = f"https://github.com/{REPO}/actions/runs/{self.FRESH}"
        for verdict, kwargs, reason in self.CASES:
            with self.subTest(verdict=verdict):
                result, _body = self.recover([], shadow_logs(**kwargs))
                self.assertEqual(1, result["runs"], "the fresh run was read")
                detail = str(result.get("detail") or "")
                self.assertIn(url, detail, "its url is written somewhere durable")
                self.assertIn(reason, detail, "its reasons are written somewhere")

    def test_overflow_on_recovery_lists_every_run_read_in_the_job_summary(
        self,
    ) -> None:
        url = f"https://github.com/{REPO}/actions/runs/{self.FRESH}"
        window = self.overflowing_window()
        self.assertGreater(len(window), 400)
        for verdict, kwargs, reason in self.CASES:
            with self.subTest(verdict=verdict):
                result, body = self.recover(window, shadow_logs(**kwargs))
                self.assertLessEqual(len(body), counter.ISSUE_BODY_LIMIT)
                self.assertIn("job summary", body, "the body names the place")
                detail = str(result.get("detail") or "")
                self.assertIn(url, detail, "the body's claim must be true")
                self.assertIn(reason, detail, "the body's claim must be true")


class CodeqlVerdictLineTests(unittest.TestCase):
    """VELOCITY-SHADOW: every verdict line the CodeQL job prints is read.

    org-ci's "Judge CodeQL results" step was rewritten in #422 (changed lines,
    touched languages only) and its verdict lines changed shape; the counter
    kept the old pattern, so every docs-classed Cursor-Governance run since
    read as ``unknown: CodeQL reports no verdict line``. The lines here are
    rendered from the workflows' own ``head_line`` templates, so a change to
    what the step prints breaks this test, not the count.
    """

    TEMPLATE = re.compile(r'head_line = f"(- CodeQL \(\{mode\}\): [^"]*)"')
    VALUES = {
        "mode": "blocking at error / high",
        "len(head)": "7",
        "len(failing)": "2",
        "len(new)": "5",
    }

    def rendered(self, workflow: str) -> list[str]:
        text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        templates = self.TEMPLATE.findall(text)
        self.assertEqual(
            4, len(templates), f"{workflow}: the step's verdict lines moved"
        )
        return [
            re.sub(r"\{([^}]*)\}", lambda m: self.VALUES[m.group(1)], t)
            for t in templates
        ]

    def test_every_verdict_line_of_the_codeql_step_is_read(self) -> None:
        expected = {
            "no base": 0,  # nothing is new without a base
            "touches no file": 0,  # no analysed language: nothing analysed
            "findings:": 2,  # the blocking results on the changed lines
            "result(s) on the changed lines, none": 5,  # results the short step skips
        }
        for workflow in ("org-ci.yml", "promotion-canary.yml"):
            for line in self.rendered(workflow):
                with self.subTest(workflow=workflow, line=line):
                    key = next(k for k in expected if k in line)
                    stamped = f"2026-12-09T18:40:08.3795787Z {line}"
                    self.assertEqual(expected[key], counter.codeql_new_results(stamped))

    def test_a_docs_run_touching_no_analysed_language_is_clean(self) -> None:
        # Cursor-Governance run 48376572623 (#1793): docs only, CodeQL ran in
        # full and analysed nothing; it was counted unknown.
        line = (
            "2026-12-09T18:40:08.3795787Z - CodeQL (blocking at error / high): "
            "pass: the change touches no file of an analysed language"
        )
        record = counter.judge_run(
            recorded_run(), recorded_jobs(), shadow_logs(codeql=line)
        )
        self.assertEqual(("clean", []), (record["verdict"], record["reasons"]))

    def test_new_results_on_the_changed_lines_are_a_mismatch_where_short(self) -> None:
        line = (
            "2026-12-09T18:40:08Z - CodeQL (blocking at error / high): "
            "pass: 3 result(s) on the changed lines, none at error / high or above"
        )
        record = counter.judge_run(
            recorded_run(), recorded_jobs(), shadow_logs(codeql=line)
        )
        self.assertEqual("mismatch", record["verdict"])
        self.assertIn(
            "mismatch: CodeQL found 3 new result(s) (short skips it)", record["reasons"]
        )

    def test_an_unrecognised_codeql_line_stays_unknown(self) -> None:
        line = "2026-12-09T18:40:08Z - CodeQL (blocking at error / high): pass: something else"
        record = counter.judge_run(
            recorded_run(), recorded_jobs(), shadow_logs(codeql=line)
        )
        self.assertEqual("unknown", record["verdict"])
        self.assertIn("unknown: CodeQL reports no verdict line", record["reasons"])


class SnapshotV4RereadTests(unittest.TestCase):
    """VELOCITY-SHADOW: a v2 or v3 snapshot is read again from the logs.

    Every snapshot written before #507 holds runs judged by a counter that could
    not read the post-#422 CodeQL verdict line, so they recorded ``unknown``
    where the logs say clean (Cursor-Governance: 53 of 55 docs-classed runs).
    Their aggregate keeps no reasons to repair, so, as for v1, the runs are
    read again from their logs; the verdict rules are unchanged.
    """

    NOW = "2026-12-04T12:00:00Z"

    def test_the_schema_is_v4(self) -> None:
        self.assertEqual("l9.shadow-mismatch-snapshot/v4", counter.SNAPSHOT_SCHEMA)

    def test_v1_v2_and_v3_snapshots_are_read_again(self) -> None:
        for version in ("v1", "v2", "v3"):
            with self.subTest(version=version):
                snapshot = {
                    "schema": f"l9.shadow-mismatch-snapshot/{version}",
                    "scanned": self.NOW,
                    "runs": [],
                    "folded": {},
                }
                body = f"<!-- l9-shadow-snapshot {json.dumps(snapshot)} -->"
                self.assertIsNone(counter.snapshot_of(body))

    def test_a_v3_unknown_is_recounted_from_its_log(self) -> None:
        # Cursor-Governance run 48376572623 (#1793): recorded unknown by the
        # pre-#507 counter; its CodeQL log says no analysed language changed.
        line = (
            "2026-12-09T18:40:08.3795787Z - CodeQL (blocking at error / high): "
            "pass: the change touches no file of an analysed language"
        )
        run = recorded_run(id=48376572623, created_at="2026-12-04T10:00:00Z")
        stale = counter.judge_run(run, recorded_jobs(), shadow_logs(codeql=line))
        stale.update(
            repository=REPO,
            verdict="unknown",
            reasons=["unknown: CodeQL reports no verdict line"],
        )
        github = FakeGitHub([run], recorded_jobs())
        github.issues = [
            snapshot_issue(
                {
                    "schema": "l9.shadow-mismatch-snapshot/v3",
                    "scanned": self.NOW,
                    "runs": [stale],
                    "folded": {},
                }
            )
        ]
        logs = shadow_logs(codeql=line)
        result = counter.run(
            github,
            lambda repository, job: logs[job],
            [REPO],
            "2026-12-02T00:00:00Z",
            "bot",
            self.NOW,
            "U",
            write=github,
        )
        counts = result["counts"][REPO]
        self.assertEqual(
            (1, 0, 0), (counts["clean"], counts["unknown"], counts["mismatch"])
        )
        snapshot = counter.snapshot_of(github.issues[0]["body"])
        self.assertEqual(counter.SNAPSHOT_SCHEMA, snapshot["schema"])


class ListingCapTests(unittest.TestCase):
    """VELOCITY-SHADOW: a listing GitHub caps at 1000 runs is split, never cut.

    The runs listing returns at most 1000 results for a query, however many
    match (Cursor-Governance: 2500 pull_request runs since 2026-12-02, every
    workflow). A back-read from BACK_READ_SINCE would otherwise read only the
    newest 1000 and drop the rest without a word.
    """

    CAP = 1000

    class Capped:
        """Serves runs by event and created range, at most CAP per query."""

        def __init__(self, runs: list[dict[str, Any]]) -> None:
            self.runs = runs
            self.queries: list[str] = []

        def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
            query = urllib.parse.parse_qs(path.split("?", 1)[1])
            created = query["created"][0]
            self.queries.append(created)
            if created.startswith(">="):
                low, high = created[2:], "9999"
            else:
                low, high = created.split("..")
            match = sorted(
                (
                    r
                    for r in self.runs
                    if r["event"] == query["event"][0]
                    and low <= r["created_at"] <= high
                ),
                key=lambda r: r["created_at"],
                reverse=True,
            )[: ListingCapTests.CAP]
            page = int(query["page"][0])
            per_page = int(query["per_page"][0])
            batch = match[(page - 1) * per_page : page * per_page]
            return 200, {"total_count": len(match), "workflow_runs": batch}

    def runs(self, count: int) -> list[dict[str, Any]]:
        start = datetime(2026, 12, 2, tzinfo=timezone.utc)
        return [
            {
                "id": 1000 + n,
                "event": "pull_request",
                "path": counter.WORKFLOW_PATH,
                "created_at": (start + timedelta(minutes=5 * n)).strftime(
                    counter.UTC_FORMAT
                ),
            }
            for n in range(count)
        ]

    def test_every_run_is_listed_past_the_cap(self) -> None:
        runs = self.runs(2500)
        listed = counter.org_ci_runs(
            self.Capped(runs), REPO, "2026-12-02T00:00:00Z", "2026-12-12T00:00:00Z"
        )
        self.assertEqual(sorted(r["id"] for r in runs), [r["id"] for r in listed])

    def test_a_listing_under_the_cap_is_one_query_per_event(self) -> None:
        github = self.Capped(self.runs(300))
        listed = counter.org_ci_runs(github, REPO, "2026-12-02T00:00:00Z")
        self.assertEqual(300, len(listed))
        self.assertEqual(5, len(github.queries))  # 4 pull_request pages, 1 merge_group

    def test_a_window_that_cannot_be_split_fails_closed(self) -> None:
        same = [
            {**run, "created_at": "2026-12-02T00:00:00Z"} for run in self.runs(1200)
        ]
        github = self.Capped(same)
        with self.assertRaises(counter.CounterError):
            counter.org_ci_runs(
                github, REPO, "2026-12-02T00:00:00Z", "2026-12-03T00:00:00Z"
            )


class PreShadowBaselineTests(unittest.TestCase):
    """VELOCITY-SHADOW: a run with no CI-CLASS line is baseline, not evidence.

    Before a repository's CI-CLASS opt-in (Cursor-Governance: #412,
    2026-12-02T10:35:56Z) its org-ci jobs print no class line. Such a run is no
    shadow observation: it is listed as ``baseline`` and kept apart from the
    shadow counts, never an agreement, a mismatch or an unknown. A run whose logs
    cannot be read stays unknown: missing evidence is not baseline.
    """

    @staticmethod
    def without_class_lines() -> dict[int, str | None]:
        return {
            job: "\n".join(
                line for line in str(text).splitlines() if "CI-CLASS" not in line
            )
            for job, text in shadow_logs().items()
        }

    def test_a_run_with_no_class_line_in_any_job_is_baseline(self) -> None:
        jobs = recorded_jobs()
        jobs[0]["conclusion"] = "failure"  # a failure before opt-in is no mismatch
        record = counter.judge_run(recorded_run(), jobs, self.without_class_lines())
        self.assertEqual("baseline", record["verdict"])
        self.assertEqual(
            ["baseline: no job logs a CI-CLASS line (before CI-CLASS opt-in)"],
            record["reasons"],
        )

    def test_unreadable_logs_stay_unknown_never_baseline(self) -> None:
        logs = self.without_class_lines()
        logs[next(iter(logs))] = None
        record = counter.judge_run(recorded_run(), recorded_jobs(), logs)
        self.assertEqual("unknown", record["verdict"])

    def test_one_job_with_a_class_line_is_a_shadow_observation(self) -> None:
        logs = self.without_class_lines()
        first = next(iter(logs))
        logs[first] = shadow_logs()[first]
        record = counter.judge_run(recorded_run(), recorded_jobs(), logs)
        self.assertNotEqual("baseline", record["verdict"])

    def test_baseline_is_tallied_apart_from_the_shadow_counts(self) -> None:
        base = counter.judge_run(
            recorded_run(), recorded_jobs(), self.without_class_lines()
        )
        base["repository"] = REPO
        shadow = counter.judge_run(
            recorded_run(id=46858121611), recorded_jobs(), shadow_logs()
        )
        shadow["repository"] = REPO
        counts = counter.tally([base, shadow])[REPO]
        self.assertEqual(
            (1, 1, 0, 0, 1),
            (
                counts["baseline"],
                counts["clean"],
                counts["mismatch"],
                counts["unknown"],
                counts["docs"],
            ),
        )
        body = counter.render([base, shadow], "2026-12-02T13:00:00Z", "U", [REPO])
        self.assertIn("Pre-shadow baseline", body)
        folded, window = counter.fold({}, [base, shadow], "2026-12-09T13:00:00Z")
        self.assertEqual([], window)
        self.assertEqual(1, folded[REPO]["counts"]["baseline"])


class ListingThroughProductionTransportTests(unittest.TestCase):
    """VELOCITY-SHADOW: a split listing passes the production transport guard.

    #510 queried a split window as ``created=A..B``. The production transport
    (``nightly_apply.http_transport``) refuses any path holding ``..``, so the
    first capped back-read on main failed (l9-ci-core run 48422598995). The
    listing here runs through that real transport, with only the network
    replaced.
    """

    def test_a_capped_listing_is_split_through_the_real_transport(self) -> None:
        capped = ListingCapTests.Capped(ListingCapTests().runs(2500))
        urls: list[str] = []

        class Response(io.BytesIO):
            status = 200

            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *args: Any) -> None:
                self.close()

        class Opener:
            def open(self, request: Any, timeout: float = 0) -> Response:
                url = request.full_url
                urls.append(url)
                path = url[len(counter.nightly_apply.API) :]
                _, body = capped("GET", path, None)
                return Response(json.dumps(body).encode("utf-8"))

        transport = counter.read_only(
            counter.nightly_apply.http_transport("token", counter.READ_PREFIX)
        )
        original = urllib.request.build_opener
        urllib.request.build_opener = lambda *a: Opener()  # type: ignore[assignment]
        try:
            listed = counter.org_ci_runs(
                transport, REPO, "2026-12-02T00:00:00Z", "2026-12-12T00:00:00Z"
            )
        finally:
            urllib.request.build_opener = original  # type: ignore[assignment]
        self.assertEqual(2500, len(listed))
        self.assertTrue(
            any("created=2026" in url for url in urls), "the window was split"
        )


OLD_RULES = "b" * 64
NEW_RULES = "a" * 64


def docs_record(
    n: int, verdict: str, hour: int, rules: str = NEW_RULES
) -> dict[str, Any]:
    """One docs-classed shadow record, ``hour`` hours after 2026-12-02T00:00Z."""
    created = datetime(2026, 12, 2, tzinfo=timezone.utc) + timedelta(hours=hour)
    return {
        "run": n,
        "url": "",
        "event": "pull_request",
        "head": "a" * 40,
        "pr": [n],
        "created": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "class": "docs",
        "mode": "shadow",
        "verdict": verdict,
        "reasons": [],
        "repository": REPO,
        "rules": rules,
    }


class RulesClockTests(unittest.TestCase):
    """DOC-CLASS (a): the exit clock restarts at the rules being measured."""

    def test_the_class_line_carries_the_rules_it_was_classed_under(self) -> None:
        found = counter.class_record(live_class_step_output("analyze"))
        self.assertRegex(found["rules"], r"^[0-9a-f]{64}$")
        record = counter.judge_run(recorded_run(), recorded_jobs(), shadow_logs())
        self.assertEqual(found["rules"], record["rules"])

    def test_the_digest_follows_the_class_policy_not_the_mode(self) -> None:
        def digest(mode: str, docs: tuple[str, ...]) -> str:
            return pr_class.rules_digest(pr_class.Policy(mode, docs_allowlist=docs))

        self.assertEqual(digest("shadow", ("docs/**",)), digest("on", ("docs/**",)))
        self.assertNotEqual(
            digest("shadow", ("docs/**",)), digest("shadow", ("docs/**/*.md",))
        )
        self.assertEqual(
            pr_class.rules_digest(
                pr_class.resolve_policy(pr_class.load_config(pr_class.CONFIG), REPO)[0]
            ),
            counter.current_rules([REPO])[REPO],
        )

    def test_a_mismatch_under_other_rules_is_prior_rules_never_counted(self) -> None:
        records = [docs_record(n, "clean", n * 5) for n in range(11)] + [
            docs_record(50, "mismatch", 1, OLD_RULES),
            docs_record(51, "unknown", 2, ""),
        ]
        self.assertFalse(counter.tally(records)[REPO]["exit_met"])
        kept, _ = counter.retire(records, {}, {REPO: NEW_RULES})
        counts = counter.tally(kept)[REPO]
        self.assertEqual(
            (0, 0, 2), (counts["mismatch"], counts["unknown"], counts["prior_rules"])
        )
        self.assertTrue(counts["exit_met"], counts)
        retired = next(r for r in kept if r["run"] == 50)
        self.assertEqual("prior_rules", retired["verdict"])
        self.assertIn(
            f"prior_rules: mismatch under rules {OLD_RULES[:12]}, not the "
            f"{NEW_RULES[:12]} now measured",
            retired["reasons"],
        )
        unrecorded = next(r for r in kept if r["run"] == 51)
        self.assertIn("under rules unrecorded", unrecorded["reasons"][-1])

    def test_a_folded_aggregate_from_other_rules_is_set_apart_not_deleted(self) -> None:
        # #421: 26 mismatches folded before any run recorded its rules.
        old = [docs_record(n, "mismatch", n, "") for n in range(26)] + [
            docs_record(100 + n, "clean", n, "") for n in range(4)
        ]
        folded, window = counter.fold({}, old, "2026-12-20T00:00:00Z")
        self.assertEqual([], window)
        self.assertEqual(26, counter.tally([], folded)[REPO]["mismatch"])
        _, retired = counter.retire([], folded, {REPO: NEW_RULES})
        aggregate = retired[REPO]
        self.assertEqual(30, aggregate["counts"]["prior_rules"])
        self.assertEqual(
            (0, 0, 0),
            tuple(aggregate["counts"][v] for v in ("clean", "mismatch", "unknown")),
        )
        self.assertEqual(
            ([], "", "", NEW_RULES),
            (
                aggregate["prs"],
                aggregate["first"],
                aggregate["last"],
                aggregate["rules"],
            ),
        )
        self.assertEqual(folded[REPO]["through"], aggregate["through"])
        self.assertTrue(counter._valid_aggregate(aggregate))
        fresh = [docs_record(200 + n, "clean", 400 + n * 5) for n in range(11)]
        counts = counter.tally(fresh, retired)[REPO]
        self.assertEqual((0, 30), (counts["mismatch"], counts["prior_rules"]))
        self.assertTrue(counts["exit_met"], counts)

    def test_evidence_folded_under_the_measured_rules_stays_measured(self) -> None:
        kept, folded = counter.retire(
            [docs_record(n, "clean", n) for n in range(3)], {}, {REPO: NEW_RULES}
        )
        folded, _ = counter.fold(folded, kept, "2026-12-20T00:00:00Z")
        self.assertEqual(NEW_RULES, folded[REPO]["rules"])
        _, again = counter.retire([], folded, {REPO: NEW_RULES})
        self.assertEqual(folded, again)
        self.assertEqual(3, counter.tally([], again)[REPO]["clean"])

    def test_without_rules_nothing_is_retired(self) -> None:
        records = [docs_record(1, "mismatch", 1, OLD_RULES)]
        kept, _ = counter.retire(records, {}, {})
        self.assertEqual("mismatch", kept[0]["verdict"])
        other = {"Quantum-L9/other": NEW_RULES}
        kept, _ = counter.retire(records, {}, other)
        self.assertEqual("mismatch", kept[0]["verdict"])

    def test_only_counted_verdicts_are_retired(self) -> None:
        records = [
            docs_record(1, verdict, 1, OLD_RULES)
            for verdict in ("not_docs", "superseded", "fallback", "baseline")
        ]
        kept, _ = counter.retire(records, {}, {REPO: NEW_RULES})
        self.assertEqual(
            ["not_docs", "superseded", "fallback", "baseline"],
            [r["verdict"] for r in kept],
        )

    def test_the_issue_lists_prior_rules_and_the_snapshot_keeps_the_digest(
        self,
    ) -> None:
        kept, folded = counter.retire(
            [docs_record(1, "mismatch", 1, OLD_RULES), docs_record(2, "clean", 2)],
            {},
            {REPO: NEW_RULES},
        )
        body = counter.render(kept, "2026-12-02T13:00:00Z", "U", [REPO], folded)
        self.assertIn("| Prior rules |", body)
        self.assertIn("counted only under the classifier rules now in force", body)
        snapshot = counter.snapshot_of(body)
        self.assertEqual(
            {1: (OLD_RULES, "prior_rules"), 2: (NEW_RULES, "clean")},
            {int(r["run"]): (r["rules"], r["verdict"]) for r in snapshot["runs"]},
        )

    def test_a_scan_restarts_the_clock_over_the_previous_issue(self) -> None:
        old = [docs_record(n, "mismatch", n, "") for n in range(26)]
        folded, _ = counter.fold({}, old, "2026-12-20T00:00:00Z")
        previous = counter.render([], "2026-12-20T00:00:00Z", "U", [REPO], folded)
        github = FakeGitHub([], [])
        github.issues = [{"number": 5, "body": previous}]
        result = counter.run(
            github,
            lambda r, j: None,
            {REPO: NEW_RULES},
            "2026-12-02T00:00:00Z",
            "bot",
            "2026-12-20T06:00:00Z",
            "",
            write=github,
        )
        counts = result["counts"][REPO]
        self.assertEqual((0, 26), (counts["mismatch"], counts["prior_rules"]))
        posted = counter.snapshot_of(github.issues[0]["body"])
        self.assertEqual(NEW_RULES, posted["folded"][REPO]["rules"])


REUSED = (
    "2026-12-17T02:07:47.5Z Repository verification: reused (run 49955993615 "
    "passed this exact tree; receipt sha256:" + "e" * 64 + ")"
)


class ReceiptReuseTests(unittest.TestCase):
    """DOC-CLASS (c): a §76 receipt-reuse skip is a valid non-run."""

    def judge(
        self, verification: str, jobs: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        return counter.judge_run(
            recorded_run(),
            jobs or recorded_jobs(),
            shadow_logs(verification=verification),
        )

    def test_a_reused_verification_is_clean_not_unknown(self) -> None:
        # Run 49956471068, the one unknown on #421 at 2026-12-17T06:45:59Z.
        record = self.judge(REUSED)
        self.assertEqual(("clean", []), (record["verdict"], record["reasons"]))
        self.assertEqual("49955993615", counter.verification_reused(REUSED))

    def test_every_statement_the_reuse_step_makes_is_read(self) -> None:
        for tests_deferred in (False, True):
            said = receipt_reuse.reuse_statement(tests_deferred)
            line = REUSED.replace("passed this exact tree", said)
            with self.subTest(said=said):
                self.assertIn(said, line)
                self.assertEqual("49955993615", counter.verification_reused(line))

    def test_no_verification_line_and_no_reuse_is_still_unknown(self) -> None:
        record = self.judge("2026-12-17T02:07:47.5Z Receipt reuse: none (no source)")
        self.assertEqual("unknown", record["verdict"])
        self.assertIn(
            "unknown: analyze reports no repository verification result",
            record["reasons"],
        )

    def test_a_reuse_claim_without_its_proof_is_not_a_reuse(self) -> None:
        for line in (
            "2026-12-17T02:07:47.5Z Repository verification: reused",
            "2026-12-17T02:07:47.5Z Repository verification: reused (run 1 passed this exact tree)",
            '2026-12-17T02:07:47.5Z [36;1m  echo "Repository verification: reused (run 1 '
            "passed this exact tree; receipt sha256:" + "e" * 64 + ')"',
        ):
            with self.subTest(line=line):
                self.assertIsNone(counter.verification_reused(line))
                self.assertEqual("unknown", self.judge(line)["verdict"])

    def test_a_reuse_never_hides_a_failed_job(self) -> None:
        jobs = recorded_jobs()
        jobs[3]["conclusion"] = "failure"  # gitleaks
        record = self.judge(REUSED, jobs)
        self.assertEqual("mismatch", record["verdict"])


if __name__ == "__main__":
    unittest.main()

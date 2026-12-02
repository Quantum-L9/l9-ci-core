"""CodeQL is one org-wide check, judging only what a change introduces (2026-11-21).

Operator decision (docs/codeql-check.md). The `codeql` job in org-ci.yml is
read-only (L9-CI-CORE-005): it uploads nothing on a pull request. It analyzes
the evaluated revision and the event's base with the same pinned CodeQL and
fails only on results the base does not have, at error level or security
severity high or above. These tests run the job's own scope and verdict
scripts against real repositories and SARIF documents, pin the wiring, and,
where a CodeQL executable is installed, run the whole job end to end.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"


def job() -> dict[str, Any]:
    return yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))["jobs"]["codeql"]


def step(identifier: str) -> dict[str, Any]:
    [found] = [s for s in job()["steps"] if s.get("id") == identifier]
    return found


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(root),
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        },
    ).stdout.strip()


def commit(root: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
        git(root, "add", "--", name)
    git(root, "commit", "-q", "--allow-empty", "-m", "c")
    return git(root, "rev-parse", "HEAD")


def run_step(
    identifier: str, cwd: Path, temp: Path, env: dict[str, str]
) -> tuple[subprocess.CompletedProcess[str], dict[str, str], str]:
    output = temp / f"output-{identifier}"
    summary = temp / "summary"
    output.write_text("", encoding="utf-8")
    summary.touch()
    completed = subprocess.run(
        ["bash", "-c", step(identifier)["run"]],
        cwd=cwd,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(temp),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
            "RUNNER_TEMP": str(temp),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    values = dict(
        line.split("=", 1)
        for line in output.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    return completed, values, summary.read_text(encoding="utf-8")


def sarif(*results: tuple[str, str, int, str], rules: dict[str, dict[str, Any]]) -> str:
    return json.dumps(
        {
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": "CodeQL",
                            "rules": [
                                {"id": key, **value} for key, value in rules.items()
                            ],
                        }
                    },
                    "results": [
                        {
                            "ruleId": rule,
                            "message": {
                                "text": f"[a user-provided value](1) reaches {rule}"
                            },
                            "locations": [
                                {
                                    "physicalLocation": {
                                        "artifactLocation": {"uri": path},
                                        "region": {"startLine": line},
                                    }
                                }
                            ],
                            "partialFingerprints": {"primaryLocationLineHash": digest},
                        }
                        for rule, path, line, digest in results
                    ],
                }
            ],
        }
    )


RULES = {
    "py/command-line-injection": {
        "defaultConfiguration": {"level": "error"},
        "properties": {"security-severity": "9.8"},
    },
    "actions/code-injection/medium": {
        "defaultConfiguration": {"level": "warning"},
        "properties": {"security-severity": "5.0"},
    },
    "py/weak-crypto": {
        "defaultConfiguration": {"level": "warning"},
        "properties": {"security-severity": "7.5"},
    },
}


class WiringTests(unittest.TestCase):
    def test_one_read_only_check_named_codeql_beside_the_others(self) -> None:
        jobs = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))["jobs"]
        codeql = jobs["codeql"]
        self.assertEqual("CodeQL", codeql["name"])
        # actions: read reads an earlier run of this workflow to verify a base
        # result before reusing it (CODEQL-BASE-REUSE); no write scope.
        self.assertEqual({"contents": "read", "actions": "read"}, codeql["permissions"])
        self.assertNotIn("needs", codeql)
        self.assertEqual(jobs["gitleaks"]["if"], codeql["if"])
        self.assertNotIn("codeql", str(jobs["analyze"].get("needs", "")))
        checkout = codeql["steps"][0]
        self.assertIs(False, checkout["with"]["persist-credentials"])
        self.assertEqual(0, checkout["with"]["fetch-depth"])

    def test_nothing_is_uploaded_and_no_codeql_action_runs(self) -> None:
        text = yaml.safe_dump(job())
        uses = [str(s.get("uses", "")) for s in job()["steps"]]
        self.assertFalse([u for u in uses if "codeql-action" in u], uses)
        self.assertNotIn("upload-sarif", text)
        self.assertNotIn("security-events", text)

    def test_the_bundle_is_version_and_checksum_pinned(self) -> None:
        script = step("codeql_install")["run"]
        self.assertRegex(script, r'CODEQL_VERSION="\d+\.\d+\.\d+"')
        self.assertRegex(script, r'CODEQL_SHA256="[0-9a-f]{64}"')
        self.assertIn('[ "${actual}" != "${CODEQL_SHA256}" ]', script)
        self.assertIn("--proto '=https'", script)

    def test_build_mode_none_and_the_security_extended_suite(self) -> None:
        script = step("codeql_analyze")["run"]
        self.assertIn("--build-mode=none", script)
        self.assertIn("codeql-suites/${language}-security-extended.qls", script)

    def test_blocking_by_default(self) -> None:
        self.assertEqual("blocking", step("codeql_verdict")["env"]["L9_CODEQL_MODE"])


class ScopeTests(unittest.TestCase):
    def scope(self, files: dict[str, str], env: dict[str, str]) -> dict[str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "repo")
            root.mkdir()
            git(root, "init", "-q", "-b", "main")
            base = commit(root, {"README.md": "x\n"})
            commit(root, files)
            completed, values, _ = run_step(
                "codeql_scope",
                root,
                Path(tmp),
                {"EVENT_NAME": "pull_request", "PR_BASE": base, **env},
            )
            self.assertEqual(0, completed.returncode, completed.stderr)
            values["expected_base"] = base
            return values

    def test_actions_with_workflows_and_each_language_by_its_files(self) -> None:
        values = self.scope(
            {
                ".github/workflows/ci.yml": "on: push\n",
                "a/x.py": "",
                "web/y.tsx": "",
                "lib/z.rb": "",
                "s/M.java": "",
            },
            {},
        )
        self.assertEqual("actions python javascript ruby java", values["languages"])
        self.assertEqual(values["expected_base"], values["base"])

    def test_an_action_definition_alone_selects_actions(self) -> None:
        values = self.scope({"tools/act/action.yaml": "runs: {}\n"}, {})
        self.assertEqual("actions", values["languages"])

    def test_a_repository_without_workflows_or_code_analyzes_nothing(self) -> None:
        values = self.scope({"docs/a.md": ""}, {})
        self.assertEqual("", values["languages"])

    def test_an_event_without_a_base_has_nothing_new(self) -> None:
        values = self.scope({"a.py": ""}, {"EVENT_NAME": "workflow_dispatch"})
        self.assertEqual("", values["base"])

    def test_a_base_outside_the_clone_fails_by_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "repo")
            root.mkdir()
            git(root, "init", "-q", "-b", "main")
            commit(root, {"a.py": ""})
            completed, _, _ = run_step(
                "codeql_scope",
                root,
                Path(tmp),
                {"EVENT_NAME": "pull_request", "PR_BASE": "1" * 40},
            )
        self.assertEqual(1, completed.returncode)
        self.assertIn("::error title=CodeQL::the event's base", completed.stdout)


class VerdictTests(unittest.TestCase):
    def verdict(
        self,
        head: str,
        base: str | None,
        *,
        mode: str = "blocking",
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            results = temp / "results"
            results.mkdir()
            (results / "head-python.sarif").write_text(head, encoding="utf-8")
            if base is not None:
                (results / "base-python.sarif").write_text(base, encoding="utf-8")
            completed, _, summary = run_step(
                "codeql_verdict",
                temp,
                temp,
                {
                    "RESULTS": str(results),
                    "LANGUAGES": "python",
                    "BASE": "" if base is None else "b" * 40,
                    "L9_CODEQL_MODE": mode,
                },
            )
        return completed, summary

    OLD = ("py/command-line-injection", "app/old.py", 4, "aaaa:1")
    NEW = ("py/command-line-injection", "app/new.py", 7, "bbbb:1")
    MEDIUM = ("actions/code-injection/medium", ".github/workflows/ci.yml", 9, "cccc:1")

    def test_a_result_the_base_already_has_is_not_judged(self) -> None:
        moved = ("py/command-line-injection", "app/old.py", 40, "aaaa:1")
        completed, summary = self.verdict(
            sarif(moved, rules=RULES), sarif(self.OLD, rules=RULES)
        )
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertIn("pass: 0 new result(s)", summary)
        self.assertNotIn("::error", completed.stdout)

    def test_a_new_high_result_fails_annotated_at_file_and_line(self) -> None:
        completed, summary = self.verdict(
            sarif(self.OLD, self.NEW, rules=RULES), sarif(self.OLD, rules=RULES)
        )
        self.assertEqual(1, completed.returncode)
        self.assertIn(
            "::error file=app/new.py,line=7,title=CodeQL py/command-line-injection::"
            "a user-provided value reaches py/command-line-injection",
            completed.stdout,
        )
        self.assertIn("findings: 1 new result(s) at error / high or above", summary)
        self.assertIn(
            "| error 9.8 | `py/command-line-injection` | `app/new.py` | 7 |", summary
        )

    def test_security_severity_high_blocks_even_at_warning_level(self) -> None:
        weak = ("py/weak-crypto", "app/c.py", 3, "dddd:1")
        completed, _ = self.verdict(sarif(weak, rules=RULES), sarif(rules=RULES))
        self.assertEqual(1, completed.returncode)

    def test_a_new_medium_result_is_reported_and_passes(self) -> None:
        completed, summary = self.verdict(
            sarif(self.MEDIUM, rules=RULES), sarif(rules=RULES)
        )
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertIn(
            "::warning file=.github/workflows/ci.yml,line=9,", completed.stdout
        )
        self.assertIn("pass: 1 new result(s), none at error / high or above", summary)

    def test_a_second_copy_of_a_known_result_is_new(self) -> None:
        twice = ("py/command-line-injection", "app/old.py", 9, "aaaa:2")
        same_key = ("py/command-line-injection", "app/old.py", 9, "aaaa:1")
        completed, _ = self.verdict(
            sarif(self.OLD, same_key, rules=RULES), sarif(self.OLD, rules=RULES)
        )
        self.assertEqual(
            1, completed.returncode, "a duplicate key beyond the base's count"
        )
        completed, _ = self.verdict(
            sarif(self.OLD, twice, rules=RULES), sarif(self.OLD, rules=RULES)
        )
        self.assertEqual(1, completed.returncode)

    def test_no_base_means_nothing_is_new_and_it_passes(self) -> None:
        completed, summary = self.verdict(sarif(self.NEW, rules=RULES), None)
        self.assertEqual(0, completed.returncode)
        self.assertIn("no base for this event, so nothing is new; 1 result(s)", summary)

    def test_advisory_mode_never_fails(self) -> None:
        completed, _ = self.verdict(
            sarif(self.NEW, rules=RULES), sarif(rules=RULES), mode="advisory"
        )
        self.assertEqual(0, completed.returncode)
        self.assertIn("::warning file=app/new.py,line=7,", completed.stdout)

    def test_a_missing_sarif_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            completed, _, _ = run_step(
                "codeql_verdict",
                temp,
                temp,
                {"RESULTS": str(temp), "LANGUAGES": "python", "BASE": ""},
            )
        self.assertNotEqual(0, completed.returncode)


class EndToEndTests(unittest.TestCase):
    """The scope, analyze and verdict steps with a real CodeQL.

    Skip condition: no ``codeql`` executable on PATH. The job downloads its
    pinned bundle (about 550 MB) at run time, which a unit test cannot; the
    scripts above are tested everywhere, this runs wherever CodeQL is installed.
    """

    def test_a_pull_request_adding_a_command_injection_fails(self) -> None:
        executable = shutil.which("codeql")
        if executable is None:
            self.skipTest("no codeql executable on PATH (see the docstring)")
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            root = temp / "repo"
            root.mkdir()
            git(root, "init", "-q", "-b", "main")
            base = commit(
                root,
                {
                    "app/a.py": "def ok():\n    return 1\n",
                    ".github/workflows/ci.yml": "on: push\njobs:\n  j:\n    runs-on: x\n"
                    "    steps:\n      - run: echo hi\n",
                },
            )
            commit(
                root,
                {
                    "web/new.js": "export const answer = 42;\n",
                    "app/b.py": textwrap.dedent(
                        """\
                        import os
                        from flask import Flask, request
                        app = Flask(__name__)

                        @app.route("/run")
                        def run():
                            os.system(request.args["cmd"])
                            return "ok"
                        """
                    ),
                },
            )
            _, scope, _ = run_step(
                "codeql_scope",
                root,
                temp,
                {"EVENT_NAME": "pull_request", "PR_BASE": base},
            )
            completed, analyzed, analyze_summary = run_step(
                "codeql_analyze",
                root,
                temp,
                {
                    "CODEQL": executable,
                    "LANGUAGES": scope["languages"],
                    "BASE": scope["base"],
                },
            )
            self.assertEqual(0, completed.returncode, completed.stderr[-2000:])
            analyze_log = completed.stdout
            # CODEQL-BASE-REUSE: every run states where each base came from.
            for language in scope["languages"].split():
                self.assertIn(f"- CodeQL {language} base: analysed", analyze_summary)
            completed, _, summary = run_step(
                "codeql_verdict",
                root,
                temp,
                {
                    "RESULTS": analyzed["directory"],
                    "LANGUAGES": scope["languages"],
                    "BASE": scope["base"],
                    "L9_CODEQL_MODE": "blocking",
                },
            )
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertRegex(
            completed.stdout,
            re.escape(
                "::error file=app/b.py,line=7,title=CodeQL py/command-line-injection::"
            ),
        )
        self.assertIn("findings: 1 new result(s)", summary)
        self.assertEqual("actions python javascript", scope["languages"])
        self.assertIn("CodeQL base javascript: no source on this side", analyze_log)


# --------------------------------------------------------------------------- base reuse

import hashlib  # noqa: E402
import http.server  # noqa: E402
import importlib.util  # noqa: E402
import io  # noqa: E402
import threading  # noqa: E402
from unittest import mock  # noqa: E402
import zipfile  # noqa: E402
import zlib  # noqa: E402


def _reuse_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "codeql_base_reuse", ROOT / "tools" / "codeql_base_reuse.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reuse = _reuse_module()
WORKFLOW = ORG_CI.read_text(encoding="utf-8")
FIXTURE = ROOT / "tests" / "fixtures" / "codeql-base-reuse" / "base-python.sarif"
BASE = "b" * 40
# org-ci.yml's git blob sha, as the reuse step takes it from git.
BLOB = subprocess.run(
    ["git", "hash-object", str(ORG_CI)], capture_output=True, text=True, check=True
).stdout.strip()
OWN_RUN, OLD_RUN, WORKFLOW_ID = 900, 800, 346276019
OLD_HEAD = "c" * 40
CODEQL_JOB_ID, ARTIFACT_ID, ANALYZE_JOB_ID = 7001, 5001, 7002
REPOSITORY = "Quantum-L9/Example"


def codeql_job(
    conclusion: str = "success", base_step: str = "success"
) -> dict[str, Any]:
    return {
        "id": CODEQL_JOB_ID,
        "run_id": OLD_RUN,
        "name": "CodeQL",
        "conclusion": conclusion,
        "steps": [
            {"name": "Reuse a verified base CodeQL result", "conclusion": "success"},
            {"name": reuse.BASE_STEP_NAME, "conclusion": base_step},
        ],
    }


def zipped(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def log_line(key: str, digest: str, run: int = OLD_RUN, head: str = OLD_HEAD) -> str:
    return f"2026-12-02T03:25:11.1234567Z {reuse.MARKER} key={key} sha256={digest} run={run} head={head}"


def cli(command: str, temp: Path, **overrides: str) -> tuple[int, str]:
    """Run the tool's CLI as the workflow does: inputs by env, files under temp."""
    workflows = temp / reuse.CORE_DIR / ".github" / "workflows"
    workflows.mkdir(parents=True, exist_ok=True)
    (workflows / "org-ci.yml").write_text(WORKFLOW, encoding="utf-8")
    output = temp / "github-output"
    output.write_text("", encoding="utf-8")
    env = {
        "RUNNER_TEMP": str(temp),
        "GITHUB_OUTPUT": str(output),
        "GITHUB_API_URL": "http://127.0.0.1:9",
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_TOKEN": "t",
        "GITHUB_RUN_ID": str(OWN_RUN),
        "L9_CODEQL_BASE": BASE,
        "L9_CODEQL_LANGUAGES": "python",
        "L9_CODEQL_VERSION": reuse.bundle(WORKFLOW)[0],
        reuse.KILL_SWITCH_ENV: "on",
        **overrides,
    }
    status = reuse.main([command], env=env)
    return status, output.read_text(encoding="utf-8")


class FakeApi:
    """The GitHub endpoints the tool reads, from dictionaries; errors on request."""

    def __init__(
        self,
        *,
        log: str,
        archive: bytes,
        workflow_id: int = WORKFLOW_ID,
        jobs: list[dict[str, Any]] | None = None,
        fail: str = "",
        artifacts: list[dict[str, Any]] | None = None,
        event: str = "pull_request",
        head_repository: str = "Quantum-L9/Example",
        analyze_log: str = "",
    ) -> None:
        self.log, self.archive, self.fail = log, archive, fail
        self.repository = REPOSITORY
        self.runs = {
            OWN_RUN: {"workflow_id": WORKFLOW_ID, "head_sha": "d" * 40},
            OLD_RUN: {
                "workflow_id": workflow_id,
                "head_sha": OLD_HEAD,
                "event": event,
                "head_repository": {"full_name": head_repository},
            },
        }
        self.jobs = [codeql_job()] if jobs is None else jobs
        # Every job's own log, by job id: the analyze job runs author code.
        self.logs = {CODEQL_JOB_ID: log, ANALYZE_JOB_ID: analyze_log}
        self.artifacts = (
            [
                {
                    "id": ARTIFACT_ID,
                    "expired": False,
                    "created_at": "2026-12-02T03:25:12Z",
                    "workflow_run": {"id": OLD_RUN},
                }
            ]
            if artifacts is None
            else artifacts
        )
        self.paths: list[str] = []

    def _check(self, path: str) -> None:
        self.paths.append(path)
        if self.fail and self.fail in path:
            raise reuse.ReuseError(f"GitHub API 403 for {path}")

    def json(self, path: str) -> Any:
        self._check(path)
        if path.startswith("actions/artifacts?name="):
            assert path.split("=", 1)[1].startswith(f"l9-codeql-base-{BASE}")
            return {"artifacts": self.artifacts}
        if path.endswith("/jobs?filter=latest&per_page=100"):
            return {"jobs": self.jobs}
        run = int(path.split("/")[2])
        return self.runs[run]

    def raw(self, path: str, limit: int) -> bytes:
        self._check(path)
        if path.startswith("actions/jobs/") and path.endswith("/logs"):
            return self.logs[int(path.split("/")[2])].encode()
        if path == f"actions/artifacts/{ARTIFACT_ID}/zip":
            return self.archive
        raise reuse.ReuseError(f"unexpected {path}")


class BaseReuseTests(unittest.TestCase):
    """CODEQL-BASE-REUSE: reuse only a fully verified base; everything else analyses."""

    def setUp(self) -> None:
        self.data = FIXTURE.read_bytes()
        self.key = reuse.key(WORKFLOW, BASE, "python")
        self.digest = hashlib.sha256(self.data).hexdigest()

    def api(self, **overrides: Any) -> FakeApi:
        options: dict[str, Any] = {
            "log": "\n".join(
                [
                    "2026-12-02T03:20:00.0Z CodeQL base python: analyzed",
                    log_line(self.key, self.digest),
                ]
            ),
            "archive": zipped({f"{self.key}.sarif": self.data}),
        }
        options.update(overrides)
        return FakeApi(**options)

    def fetch(
        self, api: FakeApi, workflow: str = WORKFLOW, language: str = "python"
    ) -> dict[str, bytes]:
        return reuse.fetch(api, workflow, BASE, [language], OWN_RUN)

    def test_a_hit_with_every_key_part_equal_reuses_the_exact_bytes(self) -> None:
        self.assertEqual({"python": self.data}, self.fetch(self.api()))

    def test_any_key_part_different_is_a_different_key(self) -> None:
        version, checksum = reuse.bundle(WORKFLOW)
        variants = {
            "base": reuse.key(WORKFLOW, "e" * 40, "python"),
            "language": reuse.key(WORKFLOW, BASE, "javascript"),
            "bundle version": reuse.key(
                WORKFLOW.replace(
                    f'CODEQL_VERSION="{version}"', 'CODEQL_VERSION="9.9.9"'
                ),
                BASE,
                "python",
            ),
            "bundle checksum": reuse.key(
                WORKFLOW.replace(checksum, "0" * 64), BASE, "python"
            ),
            # Any byte of the workflow file: its git blob sha is in the key.
            "workflow blob": reuse.key(WORKFLOW + "# moved\n", BASE, "python"),
        }
        for part, other in variants.items():
            with self.subTest(part=part):
                self.assertNotEqual(self.key, other)
        self.assertIn("security-extended.qls", reuse.SUITE)

    def test_the_workflow_blob_is_git_s_own_blob_sha_of_the_exact_bytes(self) -> None:
        self.assertEqual(BLOB, reuse.workflow_blob(WORKFLOW))
        self.assertNotEqual(BLOB, reuse.workflow_blob(WORKFLOW + "\n"))

    def test_a_language_outside_the_scope_set_is_refused(self) -> None:
        for bad in ("../x", "Python", "go", ""):
            with self.subTest(language=bad), self.assertRaises(reuse.ReuseError):
                reuse.language_of(bad)

    def test_an_installed_codeql_other_than_the_pin_reuses_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            status, output = cli("fetch", Path(tmp), L9_CODEQL_VERSION="1.0.0")
        self.assertEqual((0, "reused=\nsource=\n"), (status, output))

    def test_a_stale_bundle_key_is_analysed(self) -> None:
        """A result keyed under an older bundle is never found under the new one."""
        old_bundle = WORKFLOW.replace(reuse.bundle(WORKFLOW)[0], "2.27.4")
        stale = reuse.key(old_bundle, BASE, "python")
        api = self.api(
            log=log_line(stale, self.digest),
            archive=zipped({f"{stale}.sarif": self.data}),
        )
        self.assertEqual({}, self.fetch(api))

    def test_a_tampered_artifact_is_analysed(self) -> None:
        tampered = json.loads(self.data)
        tampered["runs"][0]["results"] = []  # hides the base's finding
        api = self.api(
            archive=zipped({f"{self.key}.sarif": json.dumps(tampered).encode()})
        )
        self.assertEqual({}, self.fetch(api))

    def test_a_fork_source_run_is_analysed(self) -> None:
        self.assertEqual({}, self.fetch(self.api(head_repository="someone/Example")))
        self.assertEqual({}, self.fetch(self.api(head_repository="")))

    def test_a_source_event_outside_the_set_is_analysed(self) -> None:
        self.assertEqual(
            frozenset({"pull_request", "merge_group", "workflow_dispatch"}),
            reuse.SOURCE_EVENTS,
        )
        for event in ("push", "schedule", "pull_request_target"):
            with self.subTest(event=event):
                self.assertEqual({}, self.fetch(self.api(event=event)))
        for event in sorted(reuse.SOURCE_EVENTS):
            with self.subTest(event=event):
                self.assertEqual(
                    {"python": self.data}, self.fetch(self.api(event=event))
                )

    def test_a_digest_line_printed_by_the_analyze_job_is_never_read(self) -> None:
        """Author code in `analyze` prints a valid-looking line; only the CodeQL job's log counts."""
        forged = self.api(
            log="2026-12-02T03:20:00.0Z CodeQL base python: analyzed",
            analyze_log=log_line(self.key, self.digest),
        )
        self.assertEqual({}, self.fetch(forged))
        self.assertNotIn(f"actions/jobs/{ANALYZE_JOB_ID}/logs", forged.paths)

    def test_a_same_named_artifact_from_a_pr_added_workflow_is_analysed(self) -> None:
        """A workflow the PR adds runs under its own workflow_id, even with a valid line."""
        self.assertEqual({}, self.fetch(self.api(workflow_id=WORKFLOW_ID + 7)))

    def test_the_source_run_is_reported_per_language(self) -> None:
        sources: dict[str, int] = {}
        reuse.fetch(self.api(), WORKFLOW, BASE, ["python"], OWN_RUN, sources)
        self.assertEqual({"python": OLD_RUN}, sources)

    def test_the_analyse_step_reads_the_hand_off_record_not_another_step(self) -> None:
        """The sink copies the analyse step alone, so it may name no other step."""
        # It may read only steps the nightly sink also carries (scope, install).
        self.assertNotIn("codeql_base_", yaml.safe_dump(step("codeql_analyze")))
        script = step("codeql_analyze")["run"]
        self.assertIn('"${RUNNER_TEMP}/codeql-base-reused"', script)
        self.assertNotIn("|| true", yaml.safe_dump(job()))

    def test_the_command_records_each_reused_language_and_its_run(self) -> None:
        fake = self.api()
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            (temp / reuse.RECORD_FILE).write_text("stale:1\n", encoding="utf-8")
            with mock.patch.object(reuse, "Api", return_value=fake):
                status, output = cli("fetch", temp)
            record = (temp / reuse.RECORD_FILE).read_text(encoding="utf-8")
            reused = (temp / reuse.RESULTS_DIR / "base-python.sarif").read_bytes()
        self.assertEqual(0, status)
        self.assertEqual(f"reused=python\nsource=python:{OLD_RUN}\n", output)
        self.assertEqual(f"python:{OLD_RUN}\n", record)
        self.assertEqual(self.data, reused)

    def test_a_failed_fetch_leaves_no_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            (temp / reuse.RECORD_FILE).write_text("stale:1\n", encoding="utf-8")
            status, output = cli("fetch", temp)  # the API is unreachable
            self.assertFalse((temp / reuse.RECORD_FILE).exists())
        self.assertEqual((0, "reused=\nsource=\n"), (status, output))

    def test_the_stage_command_stages_under_the_key_and_writes_the_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            (temp / reuse.RESULTS_DIR).mkdir()
            (temp / reuse.RESULTS_DIR / "base-python.sarif").write_bytes(self.data)
            status, output = cli(
                "stage",
                temp,
                GITHUB_RUN_ID=str(OLD_RUN),
                GITHUB_SHA=OLD_HEAD,
                GITHUB_EVENT_NAME="merge_group",
            )
            staged = sorted(p.name for p in (temp / reuse.STAGE_DIR).iterdir())
            lines = (temp / reuse.LINES_FILE).read_text(encoding="utf-8")
        self.assertEqual((0, "count=1\n"), (status, output))
        self.assertEqual([f"{self.key}.sarif"], staged)
        self.assertEqual(
            log_line(self.key, self.digest).split("Z ", 1)[1] + "\n", lines
        )

    def test_the_kill_switch_reuses_nothing(self) -> None:
        fake = self.api()
        for value in ("off", "", "ON", "1"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                with mock.patch.object(reuse, "Api", return_value=fake):
                    status, output = cli(
                        "fetch", Path(tmp), **{reuse.KILL_SWITCH_ENV: value}
                    )
                self.assertEqual((0, "reused=\nsource=\n"), (status, output))
        step_env = step("codeql_base_reuse")["env"]
        self.assertEqual("on", step_env[reuse.KILL_SWITCH_ENV])
        with tempfile.TemporaryDirectory() as tmp:
            completed, values, _ = run_step(
                "codeql_base_reuse",
                Path(tmp),
                Path(tmp),
                {"BASE": BASE, reuse.KILL_SWITCH_ENV: "off", "CORE_SHA": "a" * 40},
            )
        self.assertEqual(0, completed.returncode)
        self.assertIn("switched off", completed.stdout)
        self.assertEqual("", values["reused"])

    def _planted_after_honest(self, planted: bytes) -> dict[str, bytes]:
        api = _TwoCandidateApi(
            honest_log=log_line(self.key, self.digest),
            honest=zipped({f"{self.key}.sarif": self.data}),
            planted_log=log_line(self.key, self.digest, PLANTED_RUN, PLANTED_HEAD),
            planted=planted,
        )
        found = reuse.fetch(api, WORKFLOW, BASE, ["python"], OWN_RUN)
        self.assertIn(f"actions/artifacts/{PLANTED_ARTIFACT_ID}/zip", api.paths)
        return found

    def test_an_encrypted_member_rejects_that_candidate_only(self) -> None:
        archive = bytearray(_stored({f"{self.key}.sarif": self.data}))
        for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            at = archive.index(signature) + offset
            archive[at] |= 0x01  # general purpose flag: encrypted
        with self.assertRaises(RuntimeError):
            zipfile.ZipFile(io.BytesIO(bytes(archive))).read(f"{self.key}.sarif")
        self.assertEqual(
            {"python": self.data}, self._planted_after_honest(bytes(archive))
        )

    def test_a_corrupt_deflate_stream_rejects_that_candidate_only(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(f"{self.key}.sarif", self.data)
        corrupt = bytearray(buffer.getvalue())
        start = 30 + len(f"{self.key}.sarif")
        corrupt[start : start + 64] = b"\xff" * 64
        self.assertEqual(
            {"python": self.data}, self._planted_after_honest(bytes(corrupt))
        )

    def test_a_member_is_refused_on_its_stated_sizes_before_reading(self) -> None:
        name = f"{self.key}.sarif"
        with mock.patch.object(reuse, "MAX_MEMBER_BYTES", len(self.data) - 1):
            members = zipfile.ZipFile(io.BytesIO(_stored({name: self.data})))
            with self.assertRaisesRegex(reuse.ReuseError, "over the bound"):
                reuse.read_member(members, name)
        members = zipfile.ZipFile(io.BytesIO(_stored({name: self.data})))
        members.getinfo(name).compress_size = len(self.data) + 1
        with self.assertRaisesRegex(reuse.ReuseError, "unequal sizes"):
            reuse.read_member(members, name)
        members = zipfile.ZipFile(io.BytesIO(_stored({name: self.data})))
        self.assertEqual(self.data, reuse.read_member(members, name))

    def test_the_key_binds_the_tool_s_own_blob(self) -> None:
        tool = ROOT / "tools" / "codeql_base_reuse.py"
        expected = subprocess.run(
            ["git", "hash-object", str(tool)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(expected, reuse.tool_blob())
        with mock.patch.object(reuse, "tool_blob", return_value="f" * 40):
            moved = reuse.key(WORKFLOW, BASE, "python")
        self.assertNotEqual(self.key, moved)

    def test_a_short_class_run_reports_its_base_line(self) -> None:
        [report] = [
            s
            for s in job()["steps"]
            if s.get("name") == "Report the CodeQL base on a CI-CLASS short run"
        ]
        self.assertEqual("steps.pr_class.outputs.codeql == 'short'", report["if"])
        self.assertIn("- CodeQL base: not run (class short)", report["run"])

    def test_a_key_part_change_finds_nothing_to_reuse(self) -> None:
        version, _ = reuse.bundle(WORKFLOW)
        moved = WORKFLOW.replace(
            f'CODEQL_VERSION="{version}"', 'CODEQL_VERSION="9.9.9"'
        )
        self.assertEqual({}, self.fetch(self.api(), workflow=moved))
        self.assertEqual({}, self.fetch(self.api(), language="javascript"))

    def test_a_different_workflow_id_is_analysed(self) -> None:
        self.assertEqual({}, self.fetch(self.api(workflow_id=WORKFLOW_ID + 1)))

    def test_a_codeql_job_that_did_not_succeed_or_is_ambiguous_is_analysed(
        self,
    ) -> None:
        for jobs in (
            [],
            [codeql_job(conclusion="failure")],
            [codeql_job(base_step="skipped")],
            [codeql_job(base_step="failure")],
            [codeql_job(), {**codeql_job(), "id": CODEQL_JOB_ID + 1}],
            [{**codeql_job(), "run_id": OLD_RUN + 1}],
        ):
            with self.subTest(jobs=jobs):
                self.assertEqual({}, self.fetch(self.api(jobs=jobs)))

    def test_a_planted_artifact_with_no_logged_digest_is_analysed(self) -> None:
        planted = self.api(log="2026-12-02T03:20:00.0Z CodeQL base python: analyzed")
        self.assertEqual({}, self.fetch(planted))

    def test_a_digest_mismatch_is_analysed(self) -> None:
        swapped = self.api(archive=zipped({f"{self.key}.sarif": self.data + b" "}))
        self.assertEqual({}, self.fetch(swapped))

    def test_a_line_for_another_run_or_head_or_not_at_line_start_is_ignored(
        self,
    ) -> None:
        for log in (
            log_line(self.key, self.digest, run=OLD_RUN + 1),
            log_line(self.key, self.digest, head="e" * 40),
            "2026-12-02T03:25:11.1Z ##[warning]"
            + log_line(self.key, self.digest).split("Z ", 1)[1],
            log_line(self.key, self.digest) + " trailing",
        ):
            with self.subTest(log=log[:60]):
                self.assertEqual({}, self.fetch(self.api(log=log)))

    def test_two_digests_for_one_key_are_doubt(self) -> None:
        log = "\n".join([log_line(self.key, self.digest), log_line(self.key, "f" * 64)])
        self.assertEqual({}, self.fetch(self.api(log=log)))

    def test_a_corrupt_or_missing_sarif_is_analysed(self) -> None:
        corrupt = b"{not sarif"
        cases = {
            "corrupt": self.api(
                log=log_line(self.key, hashlib.sha256(corrupt).hexdigest()),
                archive=zipped({f"{self.key}.sarif": corrupt}),
            ),
            "missing member": self.api(archive=zipped({"other.sarif": self.data})),
            "not a zip": self.api(archive=b"PK not really"),
            "expired": self.api(
                artifacts=[
                    {
                        "id": ARTIFACT_ID,
                        "expired": True,
                        "workflow_run": {"id": OLD_RUN},
                    }
                ]
            ),
            "own run only": self.api(
                artifacts=[
                    {
                        "id": ARTIFACT_ID,
                        "expired": False,
                        "workflow_run": {"id": OWN_RUN},
                    }
                ]
            ),
        }
        for name, api in cases.items():
            with self.subTest(case=name):
                self.assertEqual({}, self.fetch(api))

    def test_an_api_error_on_any_call_is_analysed(self) -> None:
        for path in ("actions/runs/800", "/jobs?", "/logs", "/zip"):
            with self.subTest(failing=path):
                self.assertEqual({}, self.fetch(self.api(fail=path)))
        for path in ("actions/runs/900", "actions/artifacts?name="):
            failing = self.api(fail=path)
            with self.subTest(failing=path), self.assertRaises(reuse.ReuseError):
                self.fetch(failing)

    def test_the_command_never_fails_and_reports_no_reuse_on_error(self) -> None:
        for broken in (
            {"RUNNER_TEMP": ""},
            {"L9_CODEQL_LANGUAGES": "../x"},
            {"L9_CODEQL_BASE": "main"},
            {},
        ):
            with self.subTest(env=broken), tempfile.TemporaryDirectory() as tmp:
                status, output = cli("fetch", Path(tmp), **broken)
                self.assertEqual((0, "reused=\nsource=\n"), (status, output))

    def test_staged_lines_round_trip_and_skip_reused_or_unreadable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            results, stage = Path(tmp, "results"), Path(tmp, "stage")
            results.mkdir()
            (results / "base-python.sarif").write_bytes(self.data)
            (results / "base-actions.sarif").write_bytes(b"not json")
            lines = reuse.stage(
                WORKFLOW,
                BASE,
                ["python", "actions", "javascript"],
                ["javascript"],
                results,
                stage,
                OLD_RUN,
                OLD_HEAD,
            )
            self.assertEqual([log_line(self.key, self.digest).split("Z ", 1)[1]], lines)
            self.assertEqual(
                [f"{self.key}.sarif"], sorted(p.name for p in stage.iterdir())
            )
            parsed = reuse.logged_digests(
                f"2026-12-02T03:25:11.1Z {lines[0]}", OLD_RUN, OLD_HEAD
            )
            self.assertEqual({self.key: {self.digest}}, parsed)

    def test_the_run_head_is_what_the_runs_api_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp, "event.json")
            event.write_text(json.dumps({"pull_request": {"head": {"sha": OLD_HEAD}}}))
            env = {
                "GITHUB_EVENT_NAME": "pull_request",
                "GITHUB_EVENT_PATH": str(event),
                "GITHUB_SHA": "a" * 40,
            }
            self.assertEqual(OLD_HEAD, reuse.run_head(env))
            self.assertEqual(
                "a" * 40, reuse.run_head({**env, "GITHUB_EVENT_NAME": "merge_group"})
            )

    def test_the_judge_input_and_verdict_are_identical_reused_or_analysed(self) -> None:
        """Recorded fixture: a real CodeQL base SARIF (python security-extended)."""
        head = sarif(VerdictTests.OLD, VerdictTests.NEW, rules=RULES)
        verdicts = []
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            analysed, reused, stage = temp / "analysed", temp / "reused", temp / "stage"
            for directory in (analysed, reused):
                directory.mkdir()
                (directory / "head-python.sarif").write_text(head, encoding="utf-8")
            (analysed / "base-python.sarif").write_bytes(self.data)
            [line] = reuse.stage(
                WORKFLOW, BASE, ["python"], [], analysed, stage, OLD_RUN, OLD_HEAD
            )
            api = self.api(
                log=f"2026-12-02T03:25:11.1Z {line}",
                archive=zipped({p.name: p.read_bytes() for p in stage.iterdir()}),
            )
            for language, data in self.fetch(api).items():
                (reused / f"base-{language}.sarif").write_bytes(data)
            self.assertEqual(
                (analysed / "base-python.sarif").read_bytes(),
                (reused / "base-python.sarif").read_bytes(),
            )
            for directory in (analysed, reused):
                own = temp / f"run-{directory.name}"  # its own summary file
                own.mkdir()
                completed, _, summary = run_step(
                    "codeql_verdict",
                    own,
                    own,
                    {"RESULTS": str(directory), "LANGUAGES": "python", "BASE": BASE},
                )
                verdicts.append((completed.returncode, completed.stdout, summary))
        self.assertEqual(verdicts[0], verdicts[1])


class _Handler(http.server.BaseHTTPRequestHandler):
    seen: list[tuple[str, str | None]] = []

    def do_GET(self) -> None:  # noqa: N802
        _Handler.seen.append((self.path, self.headers.get("Authorization")))
        if self.path.startswith("/repos/o/r/forbidden"):
            self.send_response(403)
        elif self.path.startswith("/repos/o/r/broken"):
            self.send_response(502)
        elif self.path.startswith("/repos/o/r/redirect"):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1/insecure")
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": true}')
            return
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


class ApiTransportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.api = reuse.Api(
            f"http://127.0.0.1:{self.server.server_port}", "o/r", "secret"
        )
        _Handler.seen.clear()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_403_and_5xx_and_non_https_redirects_raise(self) -> None:
        for path in ("forbidden", "broken", "redirect"):
            with self.subTest(path=path), self.assertRaises(reuse.ReuseError):
                self.api.json(path)

    def test_the_token_goes_to_the_api_only(self) -> None:
        self.assertEqual({"ok": True}, self.api.json("fine"))
        self.assertEqual([("/repos/o/r/fine", "Bearer secret")], _Handler.seen)


class BaseReuseWiringTests(unittest.TestCase):
    def test_the_steps_sit_around_the_analysis_and_the_judge_is_untouched(self) -> None:
        ids = [s.get("id") for s in job()["steps"]]
        order = [
            "codeql_install",
            "codeql_base_reuse",
            "codeql_analyze",
            "codeql_base_stage",
            "codeql_base_upload",
            "codeql_verdict",
        ]
        self.assertEqual(order, [i for i in ids if i in order])
        self.assertEqual(
            "steps.codeql_install.outcome == 'success'", step("codeql_base_reuse")["if"]
        )
        self.assertNotIn("continue-on-error", yaml.safe_dump(job()))

    def test_the_upload_overwrites_and_is_recorded_only_after_it_succeeds(self) -> None:
        upload = step("codeql_base_upload")
        self.assertTrue(upload["uses"].startswith("actions/upload-artifact@"))
        self.assertIs(True, upload["with"]["overwrite"])
        self.assertEqual(
            "l9-codeql-base-${{ steps.codeql_scope.outputs.base }}",
            upload["with"]["name"],
        )
        [record] = [
            s
            for s in job()["steps"]
            if s.get("name") == "Record the base CodeQL result's digest"
        ]
        self.assertEqual("steps.codeql_base_upload.outcome == 'success'", record["if"])

    def test_reuse_and_stage_scripts_never_fail(self) -> None:
        for identifier in ("codeql_base_reuse", "codeql_base_stage"):
            with self.subTest(step=identifier), tempfile.TemporaryDirectory() as tmp:
                completed, values, _ = run_step(
                    identifier,
                    Path(tmp),
                    Path(tmp),
                    {
                        "BASE": "",
                        "CORE_SHA": "x",
                        "CORE": "/nonexistent",
                        "L9_CODEQL_LANGUAGES": "python",
                        "GITHUB_RUN_ID": "1",
                    },
                )
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertTrue(
                    values.get("reused") == "" or values.get("count") == "0", values
                )


# --- Audit of PR #416 (CODEQL-BASE-REUSE): one bad candidate rejects that
# candidate only. Spec, "Fail closed": any miss, mismatch, non-zip, missing
# member or corrupt SARIF "rejects that candidate (at most 5, newest first)".
# A same-repository pull request's analyze job can overwrite its own run's
# artifact after the CodeQL job logged the honest digest; that run is then the
# newest candidate. Its corrupt archive must not end the search for every pull
# request on the same base. Auditor-authored; the builder fixes the tool.
PLANTED_RUN, PLANTED_HEAD, PLANTED_JOB_ID, PLANTED_ARTIFACT_ID = (
    850,
    "e" * 40,
    7101,
    5101,
)


def _bad_crc(archive: bytes, data: bytes) -> bytes:
    """A stored zip whose member data was altered after its CRC was written."""
    index = archive.index(data)
    flipped = bytes([archive[index] ^ 0x01])
    return archive[:index] + flipped + archive[index + 1 :]


def _stored(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


class _TwoCandidateApi(FakeApi):
    """An honest older run and a newer planted run of the same workflow."""

    def __init__(
        self, *, honest_log: str, honest: bytes, planted_log: str, planted: bytes
    ) -> None:
        super().__init__(log=honest_log, archive=honest)
        self.runs[PLANTED_RUN] = {
            "workflow_id": WORKFLOW_ID,
            "head_sha": PLANTED_HEAD,
            "event": "pull_request",
            "head_repository": {"full_name": REPOSITORY},
        }
        self.logs[PLANTED_JOB_ID] = planted_log
        self.planted = planted
        self.artifacts = [
            {
                "id": PLANTED_ARTIFACT_ID,
                "expired": False,
                "created_at": "2026-12-02T04:00:00Z",
                "workflow_run": {"id": PLANTED_RUN},
            },
            *self.artifacts,
        ]

    def json(self, path: str) -> Any:
        if path == f"actions/runs/{PLANTED_RUN}/jobs?filter=latest&per_page=100":
            self._check(path)
            job = codeql_job()
            job.update({"id": PLANTED_JOB_ID, "run_id": PLANTED_RUN})
            return {"jobs": [job]}
        return super().json(path)

    def raw(self, path: str, limit: int) -> bytes:
        if path == f"actions/artifacts/{PLANTED_ARTIFACT_ID}/zip":
            self._check(path)
            return self.planted
        return super().raw(path, limit)


class AuditBadCandidateRejectedAloneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = FIXTURE.read_bytes()
        self.key = reuse.key(WORKFLOW, BASE, "python")
        self.digest = hashlib.sha256(self.data).hexdigest()
        self.honest_log = log_line(self.key, self.digest)
        self.planted_log = log_line(self.key, self.digest, PLANTED_RUN, PLANTED_HEAD)

    def _api(self, planted: bytes) -> _TwoCandidateApi:
        return _TwoCandidateApi(
            honest_log=self.honest_log,
            honest=zipped({f"{self.key}.sarif": self.data}),
            planted_log=self.planted_log,
            planted=planted,
        )

    def test_the_fixture_harness_reuses_the_honest_run_past_a_tampered_one(
        self,
    ) -> None:
        """Control: a planted member with other bytes is rejected, the older run reused."""
        api = self._api(zipped({f"{self.key}.sarif": b'{"runs":[{"results":[]}]}'}))
        sources: dict[str, int] = {}
        found = reuse.fetch(api, WORKFLOW, BASE, ["python"], OWN_RUN, sources)
        self.assertEqual({"python": self.data}, found)
        self.assertEqual({"python": OLD_RUN}, sources)

    def test_a_planted_member_with_a_bad_crc_rejects_that_candidate_only(self) -> None:
        planted = _bad_crc(_stored({f"{self.key}.sarif": self.data}), self.data)
        with self.assertRaises(
            zipfile.BadZipFile
        ):  # the planted archive really is corrupt
            zipfile.ZipFile(io.BytesIO(planted)).read(f"{self.key}.sarif")
        api = self._api(planted)
        sources: dict[str, int] = {}
        found = reuse.fetch(api, WORKFLOW, BASE, ["python"], OWN_RUN, sources)
        self.assertIn(f"actions/artifacts/{PLANTED_ARTIFACT_ID}/zip", api.paths)
        self.assertEqual({"python": self.data}, found)
        self.assertEqual({"python": OLD_RUN}, sources)


# --- Audit of PR #416, round 2: F1 named three member failures (a bad CRC, a
# corrupt deflate stream, an encrypted member). Each is the planted newest
# candidate's own fault and must reject that candidate only; the older verified
# run is still reused. Auditor-authored; the builder fixes the tool.
def _deflated(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _corrupt_deflate(archive: bytes, name: str) -> bytes:
    """Flip the first compressed bytes of the (only) member's deflate stream."""
    data = bytearray(archive)
    start = 30 + len(name.encode())
    for index in range(start, start + 6):
        data[index] ^= 0xFF
    return bytes(data)


def _encrypted_flag(archive: bytes) -> bytes:
    """Mark the (only) member encrypted in its local and central headers."""
    data = bytearray(archive)
    data[6] |= 0x01
    central = data.rfind(b"PK\x01\x02")
    data[central + 8] |= 0x01
    return bytes(data)


class AuditEveryCorruptMemberRejectedAloneTests(AuditBadCandidateRejectedAloneTests):
    def _assert_rejected_alone(
        self, planted: bytes, error: type[BaseException]
    ) -> None:
        name = f"{self.key}.sarif"
        with self.assertRaises(error):  # the planted member really is unreadable
            zipfile.ZipFile(io.BytesIO(planted)).read(name)
        api = self._api(planted)
        sources: dict[str, int] = {}
        found = reuse.fetch(api, WORKFLOW, BASE, ["python"], OWN_RUN, sources)
        self.assertIn(f"actions/artifacts/{PLANTED_ARTIFACT_ID}/zip", api.paths)
        self.assertEqual({"python": self.data}, found)
        self.assertEqual({"python": OLD_RUN}, sources)

    def test_a_planted_member_with_a_corrupt_deflate_stream_rejects_that_candidate_only(
        self,
    ) -> None:
        name = f"{self.key}.sarif"
        planted = _corrupt_deflate(_deflated({name: self.data}), name)
        self._assert_rejected_alone(planted, zlib.error)

    def test_a_planted_encrypted_member_rejects_that_candidate_only(self) -> None:
        planted = _encrypted_flag(_deflated({f"{self.key}.sarif": self.data}))
        self._assert_rejected_alone(planted, RuntimeError)


if __name__ == "__main__":
    unittest.main()

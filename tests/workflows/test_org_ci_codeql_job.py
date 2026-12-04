"""CodeQL is one org-wide check, judging only what a change brings in.

Operator decisions: docs/codeql-check.md (2026-11-21) and AGENTS.md §60
(2026-12-03, head only, changed lines). The `codeql` job in org-ci.yml is
read-only (L9-CI-CORE-005): it uploads nothing on a pull request. With a base
it analyses only the evaluated revision, only for the languages whose files the
change adds or modifies, and fails only on results located on the lines the
change adds or modifies, at error level or security severity high or above. No
base is analysed. These tests run the job's own scope and verdict scripts
against real repositories and SARIF documents, pin the wiring, and, where a
CodeQL executable is installed, run the whole job end to end.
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


def region(result: tuple[Any, ...]) -> dict[str, int]:
    """A 4-tuple is a one-line region; a 5-tuple's last item is its endLine."""
    found = {"startLine": result[2]}
    if len(result) > 4:
        found["endLine"] = result[4]
    return found


def sarif(*results: tuple[Any, ...], rules: dict[str, dict[str, Any]]) -> str:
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
                            "ruleId": result[0],
                            "message": {
                                "text": f"[a user-provided value](1) reaches {result[0]}"
                            },
                            "locations": [
                                {
                                    "physicalLocation": {
                                        "artifactLocation": {"uri": result[1]},
                                        "region": region(result),
                                    }
                                }
                            ],
                            "partialFingerprints": {
                                "primaryLocationLineHash": result[3]
                            },
                        }
                        for result in results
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
        self.assertEqual({"contents": "read"}, codeql["permissions"])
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
        self.assertFalse([u for u in uses if "upload-artifact" in u], uses)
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

    def test_memory_is_sized_to_the_runner_for_create_and_analyze(self) -> None:
        """Without --ram the raw CLI ran a ~1.1 GB heap on an 8 GB runner and
        ran out of heap on a consumer's JavaScript (CORE-CODEQL-OOM)."""
        script = step("codeql_analyze")["run"]
        create = script[script.index("database create") :]
        create = create[: create.index("|| status=$?")]
        analyze = script[script.index("database analyze") :]
        analyze = analyze[: analyze.index("> /dev/null")]
        self.assertIn('--ram="${ram}"', create)
        self.assertIn('--ram="${ram}"', analyze)
        # Every suite and the blocking verdict are unchanged by the memory fix.
        self.assertIn("security-extended.qls", analyze)
        sizing = script[script.index("total_mb=") : script.index("# The evaluated")]
        result = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", sizing + '\necho "${ram}"'],
            check=True,
            capture_output=True,
            text=True,
        )
        ram = int(result.stdout.strip().splitlines()[-1])
        self.assertGreaterEqual(ram, 2048)
        with open("/proc/meminfo", encoding="utf-8") as stream:
            total = next(
                int(line.split()[1]) // 1024
                for line in stream
                if line.startswith("MemTotal:")
            )
        self.assertEqual(ram, max(total - 1536, 2048))

    def test_only_the_head_is_analysed(self) -> None:
        script = step("codeql_analyze")["run"]
        self.assertNotIn("worktree", script)
        self.assertNotIn("BASE", script)
        self.assertNotIn("BASE", step("codeql_analyze").get("env", {}))
        self.assertIn('--source-root="${PWD}"', script)

    def test_install_and_analysis_are_skipped_when_no_language_is_in_scope(
        self,
    ) -> None:
        for identifier in ("codeql_install", "codeql_analyze"):
            self.assertIn(
                "steps.codeql_scope.outputs.languages != ''", step(identifier)["if"]
            )
        self.assertNotIn("languages", step("codeql_verdict")["if"])

    def test_blocking_by_default(self) -> None:
        self.assertEqual("blocking", step("codeql_verdict")["env"]["L9_CODEQL_MODE"])


class ScopeTests(unittest.TestCase):
    def scope(
        self,
        files: dict[str, str],
        env: dict[str, str],
        *,
        before: dict[str, str] | None = None,
        rename: tuple[str, str] | None = None,
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "repo")
            root.mkdir()
            git(root, "init", "-q", "-b", "main")
            base = commit(root, {"README.md": "x\n", **(before or {})})
            if rename:
                git(root, "mv", *rename)
            commit(root, files)
            completed, values, _ = run_step(
                "codeql_scope",
                root,
                Path(tmp),
                {"EVENT_NAME": "pull_request", "PR_BASE": base, **env},
            )
            self.assertEqual(0, completed.returncode, completed.stderr)
            found: dict[str, Any] = dict(values)
            found["expected_base"] = base
            if values.get("lines"):
                found["changed"] = json.loads(
                    Path(values["lines"]).read_text(encoding="utf-8")
                )
            return found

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

    def test_a_language_the_change_does_not_touch_is_not_analysed(self) -> None:
        values = self.scope(
            {"app/x.py": "print(2)\n"},
            {},
            before={
                ".github/workflows/ci.yml": "on: push\n",
                "app/x.py": "print(1)\n",
                "web/y.js": "1\n",
            },
        )
        self.assertEqual("python", values["languages"])

    def test_a_change_touching_no_analysed_language_analyses_nothing(self) -> None:
        values = self.scope({"docs/a.md": "y\n"}, {}, before={"app/x.py": "1\n"})
        self.assertEqual("", values["languages"])
        self.assertEqual({"docs/a.md": [[1, 1]]}, values["changed"])

    def test_an_action_definition_alone_selects_actions(self) -> None:
        values = self.scope({"tools/act/action.yaml": "runs: {}\n"}, {})
        self.assertEqual("actions", values["languages"])

    def test_the_changed_lines_are_recorded_per_file(self) -> None:
        values = self.scope(
            {"app/x.py": "a\nB\nc\nd\nE\nF\n"},
            {},
            before={"app/x.py": "a\nb\nc\nd\ne\n"},
        )
        self.assertEqual({"app/x.py": [[2, 2], [5, 6]]}, values["changed"])

    def test_an_added_line_starting_plus_plus_is_not_a_file_header(self) -> None:
        # Git renders the added line "++ value" as "+++ value" inside a hunk.
        values = self.scope(
            {"app/x.py": "a\n++ value\nc\nd\nE\n"},
            {},
            before={"app/x.py": "a\nb\nc\nd\ne\n"},
        )
        self.assertEqual({"app/x.py": [[2, 2], [5, 5]]}, values["changed"])

    def test_a_deletion_records_no_line(self) -> None:
        values = self.scope(
            {"app/x.py": "a\nc\n"}, {}, before={"app/x.py": "a\nb\nc\n"}
        )
        self.assertEqual({}, values["changed"])
        self.assertEqual("python", values["languages"])

    def test_a_pure_rename_records_no_line(self) -> None:
        body = "".join(f"line {n}\n" for n in range(20))
        values = self.scope(
            {}, {}, before={"app/old.py": body}, rename=("app/old.py", "app/new.py")
        )
        self.assertEqual({}, values["changed"])
        self.assertEqual("python", values["languages"])

    def test_an_event_without_a_base_analyses_every_language_and_records_no_lines(
        self,
    ) -> None:
        values = self.scope(
            {"a.py": ""},
            {"EVENT_NAME": "workflow_dispatch"},
            before={".github/workflows/ci.yml": "on: push\n"},
        )
        self.assertEqual("", values["base"])
        self.assertEqual("actions python", values["languages"])
        self.assertNotIn("lines", values)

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
    BASE = "b" * 40

    def verdict(
        self,
        head: str | None,
        changed: dict[str, list[list[int]]] | None,
        *,
        base: str = BASE,
        languages: str = "python",
        mode: str = "blocking",
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            results = temp / "results"
            results.mkdir()
            if head is not None:
                (results / "head-python.sarif").write_text(head, encoding="utf-8")
            env = {
                "RESULTS": str(results),
                "LANGUAGES": languages,
                "BASE": base,
                "L9_CODEQL_MODE": mode,
            }
            if changed is not None:
                lines = temp / "lines.json"
                lines.write_text(json.dumps(changed), encoding="utf-8")
                env["LINES"] = str(lines)
            completed, _, summary = run_step("codeql_verdict", temp, temp, env)
        return completed, summary

    OLD = ("py/command-line-injection", "app/old.py", 4, "aaaa:1")
    NEW = ("py/command-line-injection", "app/new.py", 7, "bbbb:1")
    MEDIUM = ("actions/code-injection/medium", ".github/workflows/ci.yml", 9, "cccc:1")

    def test_a_result_off_the_changed_lines_is_not_judged(self) -> None:
        completed, summary = self.verdict(
            sarif(self.OLD, rules=RULES),
            {"app/old.py": [[10, 12]], "app/new.py": [[1, 3]]},
        )
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertIn("pass: 0 result(s) on the changed lines", summary)
        self.assertIn(
            "1 result(s) outside the changed lines are not judged here", summary
        )
        self.assertNotIn("::error", completed.stdout)

    def test_a_high_result_on_a_changed_line_fails_annotated_at_file_and_line(
        self,
    ) -> None:
        completed, summary = self.verdict(
            sarif(self.OLD, self.NEW, rules=RULES), {"app/new.py": [[5, 9]]}
        )
        self.assertEqual(1, completed.returncode)
        self.assertIn(
            "::error file=app/new.py,line=7,title=CodeQL py/command-line-injection::"
            "a user-provided value reaches py/command-line-injection",
            completed.stdout,
        )
        self.assertIn(
            "findings: 1 result(s) at error / high or above on the changed lines",
            summary,
        )
        self.assertIn(
            "| error 9.8 | `py/command-line-injection` | `app/new.py` | 7 |", summary
        )
        self.assertNotIn("app/old.py,line=4", completed.stdout)

    def test_a_multi_line_result_overlapping_a_changed_line_is_judged(self) -> None:
        spanning = ("py/command-line-injection", "app/new.py", 3, "eeee:1", 8)
        completed, _ = self.verdict(
            sarif(spanning, rules=RULES), {"app/new.py": [[8, 8]]}
        )
        self.assertEqual(1, completed.returncode)
        completed, _ = self.verdict(
            sarif(spanning, rules=RULES), {"app/new.py": [[9, 9]]}
        )
        self.assertEqual(0, completed.returncode)

    def test_a_percent_encoded_uri_matches_its_path(self) -> None:
        spaced = ("py/command-line-injection", "app/my%20file.py", 2, "ffff:1")
        completed, _ = self.verdict(
            sarif(spaced, rules=RULES), {"app/my file.py": [[2, 2]]}
        )
        self.assertEqual(1, completed.returncode)

    def test_security_severity_high_blocks_even_at_warning_level(self) -> None:
        weak = ("py/weak-crypto", "app/c.py", 3, "dddd:1")
        completed, _ = self.verdict(sarif(weak, rules=RULES), {"app/c.py": [[3, 3]]})
        self.assertEqual(1, completed.returncode)

    def test_a_medium_result_on_a_changed_line_is_reported_and_passes(self) -> None:
        completed, summary = self.verdict(
            sarif(self.MEDIUM, rules=RULES), {".github/workflows/ci.yml": [[9, 9]]}
        )
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertIn(
            "::warning file=.github/workflows/ci.yml,line=9,", completed.stdout
        )
        self.assertIn(
            "pass: 1 result(s) on the changed lines, none at error / high or above",
            summary,
        )

    def test_no_base_means_nothing_is_new_and_it_passes(self) -> None:
        completed, summary = self.verdict(sarif(self.NEW, rules=RULES), None, base="")
        self.assertEqual(0, completed.returncode)
        self.assertIn("no base for this event, so nothing is new; 1 result(s)", summary)

    def test_no_language_in_scope_passes_without_results(self) -> None:
        completed, summary = self.verdict(None, {"docs/a.md": [[1, 1]]}, languages="")
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertIn("the change touches no file of an analysed language", summary)

    def test_unrecorded_changed_lines_fail_closed(self) -> None:
        completed, _ = self.verdict(sarif(self.NEW, rules=RULES), None)
        self.assertEqual(1, completed.returncode)
        self.assertIn("the change's lines were not recorded", completed.stdout)

    def test_advisory_mode_never_fails(self) -> None:
        completed, _ = self.verdict(
            sarif(self.NEW, rules=RULES), {"app/new.py": [[7, 7]]}, mode="advisory"
        )
        self.assertEqual(0, completed.returncode)
        self.assertIn("::warning file=app/new.py,line=7,", completed.stdout)

    def test_a_missing_sarif_fails(self) -> None:
        completed, _ = self.verdict(None, {"app/new.py": [[7, 7]]})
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
            completed, analyzed, _ = run_step(
                "codeql_analyze",
                root,
                temp,
                {"CODEQL": executable, "LANGUAGES": scope["languages"]},
            )
            self.assertEqual(0, completed.returncode, completed.stderr[-2000:])
            self.assertNotIn("base", completed.stdout)
            completed, _, summary = run_step(
                "codeql_verdict",
                root,
                temp,
                {
                    "RESULTS": analyzed["directory"],
                    "LANGUAGES": scope["languages"],
                    "BASE": scope["base"],
                    "LINES": scope["lines"],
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
        self.assertIn("findings: 1 result(s)", summary)
        # The workflow file is unchanged, so actions is not analysed.
        self.assertEqual("python javascript", scope["languages"])

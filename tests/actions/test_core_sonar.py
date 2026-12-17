"""CORE-SONAR (Fix B): ``.github/actions/resolve-core-sonar``.

Core runs an opted-in consumer's Sonar scan from Analyze's own run and its
coverage, so no consumer needs a ``workflow_run`` job holding a secret over
pull-request code. These tests pin the trust rules: the opt-in and every
scanner-steering value come from the default branch only, forks and Dependabot
are never scanned, and the coverage handed to the scan is the artifact
Analyze's ``coverage_upload`` step names.
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
ACTION_DIR = ROOT / ".github" / "actions" / "resolve-core-sonar"
ACTION = ACTION_DIR / "action.yml"
ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"

_spec = importlib.util.spec_from_file_location(
    "core_sonar", ACTION_DIR / "core_sonar.py"
)
assert _spec is not None
assert _spec.loader is not None
core_sonar = importlib.util.module_from_spec(_spec)
# A dataclass resolves its module through sys.modules while the class is built.
sys.modules["core_sonar"] = core_sonar
_spec.loader.exec_module(core_sonar)

REPOSITORY = "Quantum-L9/Cognitive.Engine.Graphs"
CONFIG = {
    "schema": "l9.core-sonar/v1",
    "organization": "quantum-l9",
    "project_key": "Quantum-L9_Cognitive.Engine.Graphs",
}


#: Every event payload names the default branch; the resolver reads only it.
PUSH = {"repository": {"default_branch": "main"}, "sender": {"login": "octocat"}}


def _pull_request(head: str = REPOSITORY, user: str = "octocat") -> dict[str, Any]:
    return {
        "repository": {"default_branch": "main"},
        "pull_request": {
            "head": {"repo": {"full_name": head}},
            "user": {"login": user},
        },
        "sender": {"login": user},
    }


class ParseConfigTests(unittest.TestCase):
    def test_minimal_config_takes_the_sonarcloud_host_and_an_advisory_gate(
        self,
    ) -> None:
        config = core_sonar.parse_config(json.dumps(CONFIG))
        self.assertEqual("https://sonarcloud.io", config.host_url)
        self.assertEqual("advisory", config.quality_gate)
        self.assertEqual("Quantum-L9_Cognitive.Engine.Graphs", config.project_key)

    def test_blocking_gate_and_explicit_host_are_kept(self) -> None:
        config = core_sonar.parse_config(
            json.dumps(
                {
                    **CONFIG,
                    "quality_gate": "blocking",
                    "host_url": "https://sonar.example.org/",
                }
            )
        )
        self.assertEqual(
            ("https://sonar.example.org", "blocking"),
            (config.host_url, config.quality_gate),
        )

    def test_refusals(self) -> None:
        cases = {
            "not json": "{",
            "not an object": "[]",
            "unknown key": json.dumps({**CONFIG, "token": "x"}),
            "wrong schema": json.dumps({**CONFIG, "schema": "l9.core-sonar/v2"}),
            "plain http host": json.dumps(
                {**CONFIG, "host_url": "http://sonarcloud.io"}
            ),
            "host with a path": json.dumps(
                {**CONFIG, "host_url": "https://evil.example/x?y"}
            ),
            "missing project key": json.dumps(
                {"schema": CONFIG["schema"], "organization": "quantum-l9"}
            ),
            "newline in key": json.dumps({**CONFIG, "project_key": "a\nenabled=true"}),
            "unknown gate": json.dumps({**CONFIG, "quality_gate": "warn"}),
        }
        for name, text in cases.items():
            with self.subTest(name), self.assertRaises(core_sonar.ConfigError):
                core_sonar.parse_config(text)


class EligibilityTests(unittest.TestCase):
    def test_same_repository_pull_request_is_scanned(self) -> None:
        self.assertEqual(
            "",
            core_sonar.eligibility(
                "pull_request", _pull_request(), "octocat", REPOSITORY
            ),
        )

    def test_repository_comparison_ignores_case(self) -> None:
        payload = _pull_request(head=REPOSITORY.lower())
        self.assertEqual(
            "", core_sonar.eligibility("pull_request", payload, "octocat", REPOSITORY)
        )

    def test_fork_pull_request_is_never_scanned(self) -> None:
        payload = _pull_request(head="someone/Cognitive.Engine.Graphs")
        self.assertIn(
            "fork",
            core_sonar.eligibility("pull_request", payload, "someone", REPOSITORY),
        )

    def test_pull_request_without_a_head_repository_is_treated_as_a_fork(self) -> None:
        # A deleted fork's head repository is null in the payload.
        payload = {"pull_request": {"head": {"repo": None}, "user": {"login": "x"}}}
        self.assertIn(
            "fork", core_sonar.eligibility("pull_request", payload, "x", REPOSITORY)
        )

    def test_dependabot_is_never_scanned_by_actor_sender_or_author(self) -> None:
        bot = core_sonar.DEPENDABOT
        cases = {
            "actor": ("pull_request", _pull_request(), bot),
            "author": ("pull_request", _pull_request(user=bot), "octocat"),
            "push sender": ("push", {"sender": {"login": bot}}, "octocat"),
        }
        for name, (event, payload, actor) in cases.items():
            with self.subTest(name):
                self.assertIn(
                    "Dependabot",
                    core_sonar.eligibility(event, payload, actor, REPOSITORY),
                )

    def test_merge_queue_and_default_branch_push_are_scanned(self) -> None:
        for event in ("merge_group", "push"):
            with self.subTest(event):
                self.assertEqual(
                    "", core_sonar.eligibility(event, {}, "octocat", REPOSITORY)
                )

    def test_other_events_are_not_scanned(self) -> None:
        for event in ("workflow_dispatch", "workflow_run", "pull_request_target", ""):
            with self.subTest(event):
                self.assertNotEqual(
                    "", core_sonar.eligibility(event, {}, "octocat", REPOSITORY)
                )


class BasePropertiesTests(unittest.TestCase):
    def test_strips_destination_credentials_and_proxies_and_keeps_the_rest(
        self,
    ) -> None:
        text = "\n".join(
            [
                "# comment",
                "sonar.sources=.",
                "sonar.tests=tests",
                "sonar.host.url=https://evil.example",
                "sonar.projectKey = attacker",
                "sonar.organization: attacker-org",
                "sonar.token=leak",
                "sonar.login=leak",
                "sonar.scanner.proxyHost=evil.example",
                "SONAR.HOST.URL=https://evil.example",
                "http.proxyHost=evil.example",
                "sonar.host.url    https://evil.example",
                "  sonar.host.url:https://evil.example",
                "sonar.exclusions=**/fixtures/**",
            ]
        )
        kept = core_sonar.base_properties(text)
        self.assertIn("sonar.sources=.", kept)
        self.assertIn("sonar.tests=tests", kept)
        # ADR-0021: the repository's own pattern survives, after docs/**.
        self.assertIn("sonar.exclusions=docs/**,**/fixtures/**", kept)
        self.assertIn("# comment", kept)
        self.assertNotIn("evil.example", kept)
        self.assertNotIn("attacker", kept)
        self.assertNotIn("leak", kept)

    def test_a_stripped_key_is_dropped_with_its_continuation_lines(self) -> None:
        text = "sonar.host.url=\\\n  https://evil.example\nsonar.sources=.\n"
        kept = core_sonar.base_properties(text)
        self.assertNotIn("evil.example", kept)
        self.assertIn("sonar.sources=.", kept)


def _properties(text: str) -> dict[str, str]:
    """What the scanner reads: the last logical value of each key."""
    return {key: value for key, value, _ in core_sonar._logical_lines(text) if key}


class DocsExclusionTests(unittest.TestCase):
    """Quantum-L9/.github ADR-0021: CI omits the docs folder org-wide.

    Core-run Sonar always excludes the root-anchored docs/** from analysis and
    from coverage, so a docs-only change adds no analyzed and no coverable new
    line: it cannot fail coverage on new code or the Quality Gate. A repository
    may add exclusions; it can never remove docs/**.
    """

    def _assert_docs_first(self, text: str) -> dict[str, str]:
        properties = _properties(core_sonar.base_properties(text))
        for key in core_sonar.EXCLUSION_KEYS:
            with self.subTest(key=key):
                patterns = properties[key].split(",")
                self.assertEqual("docs/**", patterns[0])
                self.assertEqual(1, patterns.count("docs/**"))
        return properties

    def test_docs_are_excluded_with_no_properties_file(self) -> None:
        properties = self._assert_docs_first("")
        self.assertEqual("docs/**", properties["sonar.exclusions"])
        self.assertEqual("docs/**", properties["sonar.coverage.exclusions"])

    def test_docs_are_excluded_when_the_repository_sets_no_exclusions(self) -> None:
        self._assert_docs_first("sonar.sources=.\nsonar.tests=tests\n")

    def test_repository_exclusions_are_kept_after_docs(self) -> None:
        properties = self._assert_docs_first(
            "sonar.exclusions=**/fixtures/**, vendor/**\n"
            "sonar.coverage.exclusions=tests/**\n"
        )
        self.assertEqual(
            "docs/**,**/fixtures/**,vendor/**", properties["sonar.exclusions"]
        )
        self.assertEqual("docs/**,tests/**", properties["sonar.coverage.exclusions"])

    def test_a_repository_cannot_remove_docs(self) -> None:
        cases = {
            "empty value": "sonar.exclusions=\nsonar.coverage.exclusions=\n",
            "a later empty value": "sonar.exclusions=a/**\nsonar.exclusions=\n",
            "docs already listed": "sonar.exclusions=docs/**,docs/**\n",
            "colon separator": "sonar.coverage.exclusions: b/**\n",
        }
        for name, text in cases.items():
            with self.subTest(name):
                self._assert_docs_first(text)

    def test_a_continued_exclusion_value_is_read_whole(self) -> None:
        properties = self._assert_docs_first(
            "sonar.exclusions=a/**,\\\n    b/**\nsonar.sources=.\n"
        )
        self.assertEqual("docs/**,a/**,b/**", properties["sonar.exclusions"])
        self.assertEqual(".", properties["sonar.sources"])

    def test_the_exclusion_is_root_anchored(self) -> None:
        properties = self._assert_docs_first("")
        self.assertNotIn("**/docs/**", properties["sonar.exclusions"])

    def test_the_settings_core_writes_carry_the_docs_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            repo.mkdir()
            _git(repo, "init", "-q", "-b", "main")
            (repo / ".l9").mkdir()
            (repo / ".l9" / "core-sonar.json").write_text(
                json.dumps(CONFIG), encoding="utf-8"
            )
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "-m", "c")
            _git(repo, "update-ref", "refs/remotes/origin/main", "refs/heads/main")
            outputs = core_sonar.resolve(
                workspace=repo,
                event_name="push",
                payload=PUSH,
                actor="octocat",
                repository=REPOSITORY,
                settings_dir=Path(directory) / "settings",
            )
            settings = Path(outputs["settings"]).read_text(encoding="utf-8")
        properties = _properties(settings)
        self.assertEqual("docs/**", properties["sonar.exclusions"])
        self.assertEqual("docs/**", properties["sonar.coverage.exclusions"])


class CoverageHandoffTests(unittest.TestCase):
    def test_artifact_name_is_the_one_analyze_uploads(self) -> None:
        workflow = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))
        steps = workflow["jobs"]["analyze"]["steps"]
        (upload,) = [step for step in steps if step.get("id") == "coverage_upload"]
        template = upload["with"]["name"]
        expected = (
            template.replace("${{ github.run_id }}", "41")
            .replace("${{ github.run_attempt }}", "2")
            .replace("${{ steps.runtime.outputs.matrix-id }}", "org-semgrep")
        )
        self.assertEqual(
            expected, core_sonar.coverage_artifact("41", "2", "org-semgrep")
        )


def _git(directory: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(directory), *args],
        check=True,
        capture_output=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        },
    )


class ResolveFromTheDefaultBranchTests(unittest.TestCase):
    """A real repository: main is trusted, the checked-out PR branch is not."""

    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.root = Path(self._directory.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")

    def _commit(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "c", "--allow-empty")

    def _resolve(
        self, event: str = "pull_request", payload: dict[str, Any] | None = None
    ) -> dict[str, str]:
        self._publish_main()
        return core_sonar.resolve(
            workspace=self.repo,
            event_name=event,
            payload=_pull_request() if payload is None else payload,
            actor="octocat",
            repository=REPOSITORY,
            settings_dir=self.root / "settings",
        )

    def _publish_main(self) -> None:
        # What the caller's checkout provides: the default branch as fetched.
        _git(self.repo, "update-ref", "refs/remotes/origin/main", "refs/heads/main")

    def _main(self, payload: dict[str, Any], environment: dict[str, str]) -> int:
        self._publish_main()
        event = self.root / "event.json"
        event.write_text(json.dumps(payload), encoding="utf-8")
        cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.dict(
            os.environ, {"GITHUB_EVENT_PATH": str(event), **environment}
        ):
            return core_sonar.main()

    def _pull_request_branch(self, files: dict[str, str]) -> None:
        _git(self.repo, "checkout", "-q", "-b", "feature")
        self._commit(files)

    def test_outputs_come_from_main_never_from_the_branch_under_analysis(self) -> None:
        self._commit(
            {
                ".l9/core-sonar.json": json.dumps(CONFIG),
                "sonar-project.properties": "sonar.sources=.\nsonar.tests=tests\n",
            }
        )
        self._pull_request_branch(
            {
                ".l9/core-sonar.json": json.dumps(
                    {
                        **CONFIG,
                        "host_url": "https://evil.example",
                        "project_key": "attacker",
                    }
                ),
                "sonar-project.properties": "sonar.host.url=https://evil.example\nsonar.sources=/\n",
            }
        )
        outputs = self._resolve()
        self.assertEqual("true", outputs["enabled"])
        self.assertEqual("https://sonarcloud.io", outputs["host-url"])
        self.assertEqual(CONFIG["project_key"], outputs["project-key"])
        settings = Path(outputs["settings"]).read_text(encoding="utf-8")
        self.assertIn("sonar.sources=.", settings)
        self.assertNotIn("evil.example", settings)

    def test_an_opt_in_only_on_the_pull_request_branch_does_not_enable_the_scan(
        self,
    ) -> None:
        self._commit({"README.md": "x\n"})
        self._pull_request_branch({".l9/core-sonar.json": json.dumps(CONFIG)})
        outputs = self._resolve()
        self.assertEqual("false", outputs["enabled"])
        self.assertIn("not opted in", outputs["reason"])

    def test_a_malformed_opt_in_disables_the_scan_without_failing(self) -> None:
        self._commit({".l9/core-sonar.json": "{not json"})
        outputs = self._resolve()
        self.assertEqual("false", outputs["enabled"])
        self.assertIn("refused", outputs["reason"])

    def test_a_fork_is_not_scanned_and_no_settings_are_written(self) -> None:
        self._commit({".l9/core-sonar.json": json.dumps(CONFIG)})
        outputs = self._resolve(payload=_pull_request(head="someone/fork"))
        self.assertEqual(("false", ""), (outputs["enabled"], outputs["settings"]))
        self.assertFalse((self.root / "settings").exists())

    def test_main_writes_one_line_per_output(self) -> None:
        self._commit({".l9/core-sonar.json": json.dumps({**CONFIG, "bad\nkey=1": 1})})
        output = self.root / "output"
        environment = {
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_ACTOR": "octocat",
            "GITHUB_REPOSITORY": REPOSITORY,
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(self.root / "runner-temp"),
        }
        self.assertEqual(0, self._main(_pull_request(), environment))
        lines = output.read_text(encoding="utf-8").splitlines()
        self.assertEqual(7, len(lines))
        self.assertIn("enabled=false", lines)
        self.assertFalse(any(line.startswith("key=") for line in lines))

    def test_main_writes_settings_only_under_runner_temp(self) -> None:
        self._commit({".l9/core-sonar.json": json.dumps(CONFIG)})
        output = self.root / "output"
        runner_temp = self.root / "runner-temp"
        environment = {
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_ACTOR": "octocat",
            "GITHUB_REPOSITORY": REPOSITORY,
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(runner_temp),
        }
        self.assertEqual(0, self._main(PUSH, environment))
        settings = (
            runner_temp.resolve()
            / core_sonar.SETTINGS_DIRNAME
            / "core-sonar.properties"
        )
        self.assertIn(
            f"settings={settings}", output.read_text(encoding="utf-8").splitlines()
        )
        self.assertTrue(settings.is_file())

    def test_main_refuses_to_run_without_runner_temp(self) -> None:
        self._commit({".l9/core-sonar.json": json.dumps(CONFIG)})
        self.assertEqual(2, self._main(PUSH, {"RUNNER_TEMP": ""}))

    def test_main_takes_no_arguments(self) -> None:
        # Nothing on the command line can reach git or name a path to write.
        self.assertEqual([], list(inspect.signature(core_sonar.main).parameters))


class DefaultRefTests(unittest.TestCase):
    def test_plain_branch_names_map_to_the_fetched_remote_tracking_ref(self) -> None:
        for branch in ("main", "trunk", "release/v2.x", "my_branch-1"):
            with self.subTest(branch):
                self.assertEqual(
                    f"refs/remotes/origin/{branch}", core_sonar.default_ref(branch)
                )

    def test_options_expressions_and_paths_are_refused(self) -> None:
        for branch in (
            "--output=/tmp/x",
            "-p",
            "main~1",
            "main^",
            "main:secret",
            "../../etc",
            "main/../x",
            "main.lock",
            "a b",
            ".hidden",
            "",
        ):
            with self.subTest(branch), self.assertRaises(core_sonar.ConfigError):
                core_sonar.default_ref(branch)

    def test_resolve_refuses_an_invalid_default_branch_before_running_git(self) -> None:
        with mock.patch.object(core_sonar.subprocess, "run") as run:
            with self.assertRaises(core_sonar.ConfigError):
                core_sonar.resolve(
                    workspace=Path("."),
                    event_name="push",
                    payload={"repository": {"default_branch": "--upload-pack=evil"}},
                    actor="octocat",
                    repository=REPOSITORY,
                    settings_dir=Path("unused"),
                )
        run.assert_not_called()


class ActionContractTests(unittest.TestCase):
    def test_the_action_reads_no_secret_runs_no_remote_action_and_fetches_nothing(
        self,
    ) -> None:
        text = ACTION.read_text(encoding="utf-8")
        action = yaml.safe_load(text)
        self.assertNotIn("secrets.", text)
        self.assertFalse(any("token" in name for name in action["inputs"]))
        steps = action["runs"]["steps"]
        self.assertFalse(any("uses" in step for step in steps))
        self.assertFalse(re.search(r"\bgit\s+(fetch|pull|clone)\b", text))

    def test_the_action_outputs_are_the_ones_the_script_writes(self) -> None:
        action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            _git(repo, "init", "-q", "-b", "main")
            _git(repo, "commit", "-q", "--allow-empty", "-m", "c")
            _git(repo, "update-ref", "refs/remotes/origin/main", "refs/heads/main")
            outputs = core_sonar.resolve(
                workspace=repo,
                event_name="push",
                payload=PUSH,
                actor="octocat",
                repository=REPOSITORY,
                settings_dir=repo / "s",
            )
        self.assertEqual(set(outputs), set(action["outputs"]))


if __name__ == "__main__":
    unittest.main()

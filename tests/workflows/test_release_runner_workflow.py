"""Structure of the Core-hosted release runner (``release-runner.yml``).

Locks the operator decisions of 2026-11-15: the engine and this workflow live
in Core, never inside the org-CI required workflow; the workflow is reusable
(``workflow_call`` only) and is scheduled by the repository that already holds
the repo-birth App credential, whose ``repo-birth`` environment supplies it (no
new App, secret or environment); Core is checked out at the exact commit the
caller pins; GITHUB_TOKEN stays read-only; every write uses a per-repository
App installation token; one repository's failure never blocks another.
"""

from __future__ import annotations

import base64
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_release import gitops  # noqa: E402

WORKFLOW = ROOT / ".github" / "workflows" / "release-runner.yml"
ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"
APP_TOKEN = "actions/create-github-app-token@"


def load() -> dict:
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # PyYAML reads the bare `on` key as boolean True.
    document["on"] = document.pop(True)
    return document


def app_steps(job: dict) -> list[dict]:
    return [
        step for step in job["steps"] if str(step.get("uses", "")).startswith(APP_TOKEN)
    ]


class ReleaseRunnerWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = load()
        self.jobs = self.workflow["jobs"]

    def test_trigger_is_workflow_call_only(self) -> None:
        # Core holds no release credential, so a Core-side schedule or
        # dispatch could only fail; the caller owns the schedule.
        self.assertEqual({"workflow_call"}, set(self.workflow["on"]))
        inputs = self.workflow["on"]["workflow_call"]["inputs"]
        self.assertEqual(
            {"repository", "core-ref", "environment", "discovery"}, set(inputs)
        )
        self.assertIs(False, inputs["discovery"]["required"])
        self.assertIs(True, inputs["core-ref"]["required"])
        self.assertEqual("", inputs["repository"]["default"])
        self.assertEqual("repo-birth", inputs["environment"]["default"])
        # Exactly the one existing secret, passed by name (never inherit-all).
        secrets = self.workflow["on"]["workflow_call"]["secrets"]
        self.assertEqual({"BIRTH_APP_PRIVATE_KEY"}, set(secrets))
        self.assertIs(False, secrets["BIRTH_APP_PRIVATE_KEY"]["required"])

    def test_github_context_is_never_read_as_core_identity(self) -> None:
        # In a reusable workflow the github context is the caller's: github.sha
        # is the caller's commit and github.event_name the caller's event.
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("github.sha", text)
        self.assertNotIn("github.event_name", text)
        self.assertNotIn("github.workflow_sha", text)

    def test_core_is_checked_out_at_the_pinned_commit_and_verified(self) -> None:
        for name in ("discover", "release"):
            steps = self.jobs[name]["steps"]
            checkouts = [
                s
                for s in steps
                if str(s.get("uses", "")).startswith("actions/checkout@")
            ]
            with self.subTest(job=name):
                self.assertEqual(1, len(checkouts))
                self.assertEqual(
                    "Quantum-L9/l9-ci-core", checkouts[0]["with"]["repository"]
                )
                self.assertEqual("${{ inputs.core-ref }}", checkouts[0]["with"]["ref"])
                guard = steps[steps.index(checkouts[0]) + 1]
                self.assertEqual("${{ inputs.core-ref }}", guard["env"]["CORE_REF"])
                self.assertIn("^[0-9a-f]{40}$", guard["run"])
                self.assertIn('"$(git rev-parse HEAD)" = "${CORE_REF}"', guard["run"])

    def test_engine_revision_is_the_pinned_core_commit(self) -> None:
        envs = [
            step.get("env", {})
            for step in self.jobs["release"]["steps"]
            if "L9_RELEASE_ENGINE_REVISION" in step.get("env", {})
        ]
        self.assertEqual(2, len(envs))
        for env in envs:
            self.assertEqual(
                "${{ inputs.core-ref }}", env["L9_RELEASE_ENGINE_REVISION"]
            )

    def test_one_repository_release_is_strict_whatever_the_caller_event(self) -> None:
        steps = {s.get("id"): s for s in self.jobs["discover"]["steps"]}
        self.assertEqual(
            "${{ inputs.repository }}", steps["members"]["env"]["DISPATCHED"]
        )
        self.assertEqual(
            "${{ inputs.repository != '' }}", steps["discover"]["env"]["STRICT"]
        )

    def test_github_token_is_read_only(self) -> None:
        self.assertEqual({"contents": "read"}, self.workflow["permissions"])
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(
            [],
            re.findall(
                r"(?m)^\s+[a-z-]+:\s+write\s*$",
                text.replace("permission-contents: write", ""),
            ),
        )

    def test_credentials_only_from_the_caller_environment(self) -> None:
        for name, job in self.jobs.items():
            dumped = yaml.safe_dump(job)
            credentialed = "secrets." in dumped or "vars." in dumped
            with self.subTest(job=name):
                if credentialed:
                    self.assertEqual(
                        "${{ inputs.environment }}", job.get("environment")
                    )
        text = WORKFLOW.read_text(encoding="utf-8")
        # The existing repo-birth credential names; no release-only credential.
        self.assertEqual(
            {"secrets.BIRTH_APP_PRIVATE_KEY"},
            set(re.findall(r"secrets\.[A-Z_]+", text)),
        )
        self.assertEqual({"vars.BIRTH_APP_ID"}, set(re.findall(r"vars\.[A-Z_]+", text)))
        self.assertNotIn("release-runner", yaml.safe_dump(self.jobs))
        for name, count in (("discover", 2), ("release", 3)):
            steps = app_steps(self.jobs[name])
            self.assertEqual(count, len(steps), name)
            for step in steps:
                with self.subTest(job=name, step=step.get("id")):
                    self.assertEqual("${{ vars.BIRTH_APP_ID }}", step["with"]["app-id"])
                    self.assertEqual(
                        "${{ secrets.BIRTH_APP_PRIVATE_KEY }}",
                        step["with"]["private-key"],
                    )

    def test_discovery_token_is_scoped_to_registry_members_read_only(self) -> None:
        steps = {s.get("id"): s for s in app_steps(self.jobs["discover"])}
        self.assertEqual({"app", "org_app"}, set(steps))
        step = steps["app"]
        self.assertEqual("inputs.discovery == 'registry'", step["if"])
        self.assertEqual(
            "${{ steps.members.outputs.repositories }}", step["with"]["repositories"]
        )
        self.assertEqual("read", step["with"]["permission-contents"])
        self.assertEqual("read", step["with"]["permission-metadata"])

    def test_organization_token_is_installation_wide_read_only(self) -> None:
        # REL-REGISTRY-FREE (CTO answer 2026-12-11): the existing installation,
        # read-only, only in organization mode; no new credential.
        steps = {s.get("id"): s for s in app_steps(self.jobs["discover"])}
        step = steps["org_app"]
        self.assertEqual("inputs.discovery == 'organization'", step["if"])
        self.assertEqual(
            {
                "app-id",
                "private-key",
                "owner",
                "permission-contents",
                "permission-metadata",
            },
            set(step["with"]),
        )
        self.assertEqual("${{ github.repository_owner }}", step["with"]["owner"])
        self.assertEqual("read", step["with"]["permission-contents"])
        self.assertEqual("read", step["with"]["permission-metadata"])

    def test_discovery_mode_defaults_to_registry_and_is_closed(self) -> None:
        inputs = self.workflow["on"]["workflow_call"]["inputs"]
        self.assertEqual("registry", inputs["discovery"]["default"])
        steps = self.jobs["discover"]["steps"]
        (guard,) = [
            s for s in steps if s.get("name") == "Refuse an unknown discovery mode"
        ]
        self.assertIn("registry|organization) ;;", guard["run"])
        self.assertIn("exit 1", guard["run"])
        first_mode_step = next(i for i, s in enumerate(steps) if "if" in s)
        self.assertLess(steps.index(guard), first_mode_step)
        by_id = {s.get("id"): s for s in steps}
        self.assertEqual("inputs.discovery == 'registry'", by_id["members"]["if"])
        self.assertEqual(
            "inputs.discovery == 'organization'", by_id["organization"]["if"]
        )
        self.assertNotIn("if", by_id["discover"])
        self.assertEqual(
            "${{ steps.app.outputs.token || steps.org_app.outputs.token }}",
            by_id["discover"]["env"]["GH_TOKEN"],
        )

    def test_release_token_is_one_repository_contents_write(self) -> None:
        minted = app_steps(self.jobs["release"])
        self.assertEqual(
            ["app", "receipts_app", "publish_app"], [step["id"] for step in minted]
        )
        # The one that is not a write token reads the target's own nightly runs.
        reader = minted.pop(1)
        self.assertEqual("${{ matrix.name }}", reader["with"]["repositories"])
        self.assertEqual(
            {"permission-actions": "read", "permission-contents": "read"},
            {k: v for k, v in reader["with"].items() if k.startswith("permission-")},
        )
        steps = minted
        for step in steps:
            with self.subTest(step=step["id"]):
                self.assertEqual("${{ matrix.name }}", step["with"]["repositories"])
                self.assertEqual("write", step["with"]["permission-contents"])
                self.assertEqual(
                    {
                        "app-id",
                        "private-key",
                        "owner",
                        "repositories",
                        "permission-contents",
                    },
                    set(step["with"]),
                )

    def test_publish_mints_its_own_token_after_the_build(self) -> None:
        """An installation token lives one hour; the build can outlast it.

        Run 50998119912 published 69 minutes after the job's token was minted
        and git fell back to a disabled username prompt. Publish uses a token
        minted after the build, and the build step carries no credential.
        """

        steps = self.jobs["release"]["steps"]
        names = [step.get("name") for step in steps]
        built = steps[names.index("Build (make-v1 phases, then two clean rounds)")]
        published = steps[names.index("Publish and verify")]
        by_id = {step.get("id"): step for step in steps}
        fresh = by_id["publish_app"]
        self.assertEqual(steps.index(published) - 1, steps.index(fresh))
        self.assertLess(steps.index(built), steps.index(fresh))
        self.assertEqual(published["if"], fresh["if"])
        self.assertEqual(
            "${{ steps.publish_app.outputs.token }}", published["env"]["GH_TOKEN"]
        )
        self.assertEqual(
            "${{ steps.app.outputs.token }}", by_id["plan"]["env"]["GH_TOKEN"]
        )
        for key in built.get("env", {}):
            self.assertNotIn("TOKEN", key)
        self.assertNotIn("GIT_CONFIG", built["run"])
        self.assertNotIn("extraheader", built["run"])

    def test_failure_isolation_and_per_repository_concurrency(self) -> None:
        release = self.jobs["release"]
        self.assertIs(False, release["strategy"]["fail-fast"])
        self.assertEqual(
            "l9-release-${{ matrix.repository }}", release["concurrency"]["group"]
        )
        self.assertIs(False, release["concurrency"]["cancel-in-progress"])
        report = self.jobs["report"]
        self.assertEqual("always()", report["if"])
        self.assertEqual({}, report["permissions"])

    def test_release_runs_build_with_phases_then_publish(self) -> None:
        runs = "\n".join(
            str(step.get("run", "")) for step in self.jobs["release"]["steps"]
        )
        self.assertIn("plan", runs)
        self.assertIn("--phases run", runs)
        self.assertIn("publish --dist", runs)
        self.assertNotIn("${{", runs)  # expressions arrive through env only

    def test_build_offers_main_test_receipt_qualified_first(self) -> None:
        """Part D: the job qualifies main's own nightly receipt for the exact
        commit, records a refusal instead of failing, and offers it to the build, which still
        runs ``--phases run`` and decides for itself."""

        steps = self.jobs["release"]["steps"]
        names = [step.get("name") for step in steps]
        qualify = steps[names.index("Qualify main's test receipt for this commit")]
        built = steps[names.index("Build (make-v1 phases, then two clean rounds)")]
        self.assertLess(steps.index(qualify), steps.index(built))
        # Fail-closed workflow integrity: the stage itself never refuses, so
        # no step is fail-open (tools/check_workflow_integrity.py).
        self.assertNotIn("continue-on-error", qualify)
        self.assertEqual("steps.plan.outputs.work_pending == 'true'", qualify["if"])
        self.assertEqual(
            "${{ github.token }}", qualify["env"]["L9_RELEASE_RECEIPT_TOKEN"]
        )
        self.assertIn("qualify-tests > ", qualify["run"])
        # The decision is visible in the run's log, not only in the file.
        self.assertIn('cat "${record}"', qualify["run"])
        self.assertIn("--phases run", built["run"])
        self.assertIn("--test-receipt", built["run"])
        self.assertNotIn("L9_RELEASE_RECEIPT_TOKEN", built.get("env", {}))
        self.assertEqual({"contents": "read"}, self.jobs["release"]["permissions"])

    def test_every_step_after_the_plan_uses_the_commit_the_plan_names(self) -> None:
        """An interrupted release is finished at the commit already tagged, so
        the plan, not the checked-out head, decides what is built."""

        steps = self.jobs["release"]["steps"]
        commits = {
            step["name"]: step["env"]["COMMIT"]
            for step in steps
            if "COMMIT" in step.get("env", {})
        }
        self.assertEqual("${{ steps.target.outputs.commit }}", commits.pop("Plan"))
        self.assertEqual(
            {
                "Qualify main's test receipt for this commit",
                "Build (make-v1 phases, then two clean rounds)",
                "Publish and verify",
            },
            set(commits),
        )
        self.assertEqual({"${{ steps.plan.outputs.commit }}"}, set(commits.values()))

    def test_org_ci_carries_no_release_job(self) -> None:
        text = ORG_CI.read_text(encoding="utf-8")
        self.assertNotIn("release-engine", text)
        self.assertNotIn("l9_release", text)


def _git(cwd: pathlib.Path, env: dict[str, str], *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


class TargetCheckoutBranchRefTests(unittest.TestCase):
    """The build's phases clone resolves ``origin/<default branch>``.

    CEG c01fd557: the target checkout held only a detached FETCH_HEAD, and
    ``gitops.clean_clone`` copies ``refs/heads/*`` only, so a CEG test that
    reads ``origin/main`` (and then ``git fetch origin main``) failed in the
    phases clone. The "target" step runs here verbatim, against a local bare
    repository that stands in for github.com through ``url.<base>.insteadOf``.
    """

    def test_phases_clone_resolves_the_default_branch(self) -> None:
        steps = load()["jobs"]["release"]["steps"]
        [step] = [s for s in steps if s.get("id") == "target"]
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            remotes = base / "github"
            env = {
                "PATH": os.environ["PATH"],
                "HOME": str(base),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@example.test",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@example.test",
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"url.{remotes.as_uri()}/.insteadOf",
                "GIT_CONFIG_VALUE_0": "https://github.com/",
            }
            bare = remotes / "Quantum-L9" / "fixture.git"
            bare.mkdir(parents=True)
            _git(bare, env, "init", "--quiet", "--bare")
            seed = base / "seed"
            seed.mkdir()
            _git(seed, env, "init", "--quiet", "-b", "main")
            (seed / "README").write_text("fixture\n", encoding="utf-8")
            _git(seed, env, "add", "README")
            _git(seed, env, "commit", "--quiet", "-m", "seed")
            _git(seed, env, "push", "--quiet", str(bare), "main:main")
            expected = _git(seed, env, "rev-parse", "HEAD")

            runner = base / "runner"
            runner.mkdir()
            output = base / "github_output"
            output.touch()
            step_env = {
                **env,
                "TOKEN": "fixture-token",
                "REPOSITORY": "Quantum-L9/fixture",
                "BRANCH": "main",
                "GITHUB_OUTPUT": str(output),
            }
            subprocess.run(
                ["bash", "-c", step["run"]], cwd=runner, env=step_env, check=True
            )
            self.assertEqual(
                f"commit={expected}", output.read_text(encoding="utf-8").strip()
            )

            phases = base / "phases"
            gitops.clean_clone(runner / "target", phases, expected)
            resolved = _git(
                phases, env, "rev-parse", "--verify", "origin/main^{commit}"
            )
            self.assertEqual(expected, resolved)
            self.assertEqual(expected, _git(phases, env, "rev-parse", "HEAD"))
            # The phases clone names the target's GitHub origin, not the
            # target directory: Cursor-Governance's 4.0.0 test phase failed
            # where its tests read their identity from origin (run 50957512085).
            self.assertEqual(
                "https://github.com/Quantum-L9/fixture.git",
                _git(phases, env, "config", "--get", "remote.origin.url"),
            )
            # The fetch credential is never written to disk: neither the target
            # nor the phases clone the target's own code runs in holds it.
            basic = base64.b64encode(b"x-access-token:fixture-token").decode()
            for checkout in (runner / "target", phases):
                config = (checkout / ".git" / "config").read_text(encoding="utf-8")
                self.assertNotIn("extraheader", config)
                self.assertNotIn(basic, config)


class RemoteCredentialStepTests(unittest.TestCase):
    """Plan and publish authenticate git to the target origin themselves.

    Each step's shell runs here verbatim with a stand-in ``python3`` that
    records the http.extraheader git would send from that process. Without
    it, an origin read or tag push is unauthenticated: run 50998119912 failed
    publish with "could not read Username for 'https://github.com'".
    """

    def _header_seen(self, step_name: str, token: str) -> str:
        steps = load()["jobs"]["release"]["steps"]
        [step] = [s for s in steps if s.get("name") == step_name]
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            bin_dir = base / "bin"
            bin_dir.mkdir()
            seen = base / "seen"
            stub = bin_dir / "python3"
            stub.write_text(
                "#!/bin/sh\n"
                "git config --get http.https://github.com/.extraheader"
                f' > "{seen}" || : > "{seen}"\n',
                encoding="utf-8",
            )
            stub.chmod(0o755)
            env = {
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                "HOME": str(base),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GH_TOKEN": token,
                "REPOSITORY": "Quantum-L9/fixture",
                "COMMIT": "0" * 40,
                "RUNNER_TEMP": str(base),
            }
            subprocess.run(
                ["bash", "-c", step["run"]],
                cwd=base,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            return seen.read_text(encoding="utf-8").strip()

    def test_publish_sends_the_fresh_token_to_the_origin(self) -> None:
        basic = base64.b64encode(b"x-access-token:publish-token").decode()
        self.assertEqual(
            f"AUTHORIZATION: basic {basic}",
            self._header_seen("Publish and verify", "publish-token"),
        )

    def test_plan_sends_its_token_to_the_origin(self) -> None:
        basic = base64.b64encode(b"x-access-token:plan-token").decode()
        self.assertEqual(
            f"AUTHORIZATION: basic {basic}", self._header_seen("Plan", "plan-token")
        )


class CleanCloneOriginTests(unittest.TestCase):
    """``gitops.clean_clone`` copies the source's origin URL, never credentials."""

    def _source(self, base: pathlib.Path, env: dict[str, str], origin: str | None):
        source = base / "source"
        source.mkdir()
        _git(source, env, "init", "--quiet", "-b", "main")
        (source / "README").write_text("fixture\n", encoding="utf-8")
        _git(source, env, "add", "README")
        _git(source, env, "commit", "--quiet", "-m", "seed")
        if origin is not None:
            _git(source, env, "remote", "add", "origin", origin)
        return source, _git(source, env, "rev-parse", "HEAD")

    def _env(self, base: pathlib.Path) -> dict[str, str]:
        return {
            "PATH": os.environ["PATH"],
            "HOME": str(base),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.test",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.test",
        }

    def _clone_origin(self, origin: str | None) -> tuple[str, pathlib.Path]:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            env = self._env(base)
            source, commit = self._source(base, env, origin)
            phases = base / "phases"
            gitops.clean_clone(source, phases, commit)
            return _git(phases, env, "remote", "get-url", "origin"), source

    def test_the_source_origin_url_is_copied(self) -> None:
        url, _ = self._clone_origin("https://github.com/Quantum-L9/fixture.git")
        self.assertEqual("https://github.com/Quantum-L9/fixture.git", url)

    def test_a_url_with_credentials_is_not_copied(self) -> None:
        url, source = self._clone_origin(
            "https://x-access-token:secret@github.com/Quantum-L9/fixture.git"
        )
        self.assertNotIn("secret", url)
        self.assertEqual(str(source), url)

    def test_a_source_without_origin_keeps_the_local_origin(self) -> None:
        url, source = self._clone_origin(None)
        self.assertEqual(str(source), url)


if __name__ == "__main__":
    unittest.main()

"""CORE-SAFECHECKOUT: a caller-chosen revision is checked out only once proven.

The proof is exercised against a stub GitHub API and the checkout against a
stub git, so every refusal is shown to happen before git runs at all, and every
acceptance to fetch the proven commit, never the raw input.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ACTION_DIR = ROOT / ".github" / "actions" / "trusted-checkout"
SCRIPT = ACTION_DIR / "trusted_checkout.py"
ACTION = ACTION_DIR / "action.yml"
FIXTURE = ROOT / ".github" / "workflows" / "trusted-checkout-consumer-fixture.yml"

# The tests print it, and Core's runs are public: a placeholder, never a real
# private repository (AGENTS.md section 114).
REPO = "example/private-repo"
SHA = "3d7212355cfa7db838807c2f39181cf95473ca76"
OTHER = "0123456789abcdef0123456789abcdef01234567"
TAG_OBJECT = "fedcba9876543210fedcba9876543210fedcba98"
TOKEN = "ghs_test_token_not_a_real_secret"


def _load():
    spec = importlib.util.spec_from_file_location("trusted_checkout", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tc = _load()


class StubAPI:
    """A GitHub API that answers from a dict and records every path asked."""

    def __init__(self, answers: dict[str, dict | Exception]) -> None:
        self.answers = answers
        self.calls: list[str] = []

    def __call__(self, path: str) -> dict:
        self.calls.append(path)
        answer = self.answers.get(path)
        if answer is None:
            raise tc.TrustError(f"GitHub API {path} answered HTTP 404")
        if isinstance(answer, Exception):
            raise answer
        return answer


def compare_api(status: str | None, branch: str = "main") -> StubAPI:
    answer: dict = {} if status is None else {"status": status}
    return StubAPI(
        {
            f"/repos/{REPO}": {"default_branch": branch},
            f"/repos/{REPO}/compare/{branch}...{SHA}": answer,
        }
    )


def prove(api: StubAPI, ref: str = SHA, **overrides):
    arguments = {
        "repository": REPO,
        "ref": ref,
        "run_repository": "Quantum-L9/Enrichment.Inference.Engine",
        "run_sha": OTHER,
        "allow_run_commit": True,
        "tags": (),
    }
    arguments.update(overrides)
    return tc.prove(api, **arguments)


class RefusedRevisionTests(unittest.TestCase):
    """An untrusted ref fails closed: no proof, and so no checkout."""

    def test_a_commit_ahead_of_or_diverged_from_the_default_branch_is_refused(
        self,
    ) -> None:
        for status in ("ahead", "diverged", "", "unknown"):
            with self.subTest(status=status):
                api = compare_api(status)
                with self.assertRaisesRegex(tc.TrustError, "not reachable"):
                    prove(api)

    def test_a_compare_answer_without_a_status_is_refused(self) -> None:
        api = compare_api(None)
        with self.assertRaisesRegex(tc.TrustError, "not reachable"):
            prove(api)

    def test_an_api_failure_fails_closed(self) -> None:
        api = StubAPI({f"/repos/{REPO}": {"default_branch": "main"}})
        with self.assertRaisesRegex(tc.TrustError, "HTTP 404"):
            prove(api)
        branchless = StubAPI({f"/repos/{REPO}": {}})
        with self.assertRaisesRegex(tc.TrustError, "no default branch"):
            prove(branchless)

    def test_a_ref_that_is_not_an_exact_commit_or_admitted_tag_is_refused_unasked(
        self,
    ) -> None:
        for ref in (
            "main",
            "refs/pull/12/head",
            "refs/heads/main",
            SHA[:12],
            SHA.upper(),
            SHA + "0",
            "",
            "v1.2.3",
            "-v1",
        ):
            with self.subTest(ref=ref):
                api = compare_api("identical")
                with self.assertRaisesRegex(tc.TrustError, "neither a full 40-hex"):
                    prove(api, ref)
                self.assertEqual([], api.calls)

    def test_a_tag_outside_the_admitted_patterns_is_refused(self) -> None:
        api = StubAPI({})
        with self.assertRaises(tc.TrustError):
            prove(api, "v2.0.0", tags=("v1.*",))
        self.assertEqual([], api.calls)

    def test_admitting_every_tag_is_refused(self) -> None:
        for pattern in ("*", "**"):
            with self.subTest(pattern=pattern):
                with self.assertRaisesRegex(tc.TrustError, "every tag"):
                    tc.admitted_patterns(f"v1.*\n{pattern}\n")

    def test_a_tag_that_does_not_resolve_to_a_commit_is_refused(self) -> None:
        api = StubAPI(
            {
                f"/repos/{REPO}/git/ref/tags/v1.0.0": {
                    "object": {"type": "tree", "sha": SHA}
                }
            }
        )
        with self.assertRaisesRegex(tc.TrustError, "does not resolve"):
            prove(api, "v1.0.0", tags=("v*",))

    def test_the_run_commit_rule_trusts_only_this_repository_and_this_sha(self) -> None:
        for run_repository, run_sha in ((REPO, OTHER), ("Quantum-L9/other", SHA)):
            with self.subTest(run_repository=run_repository, run_sha=run_sha):
                api = compare_api("ahead")
                with self.assertRaisesRegex(tc.TrustError, "not reachable"):
                    prove(
                        api,
                        run_repository=run_repository,
                        run_sha=run_sha,
                    )

    def test_the_run_commit_rule_can_be_turned_off(self) -> None:
        api = compare_api("ahead")
        with self.assertRaisesRegex(tc.TrustError, "not reachable"):
            prove(
                api,
                run_repository=REPO,
                run_sha=SHA,
                allow_run_commit=False,
            )

    def test_a_bad_repository_path_or_depth_is_refused(self) -> None:
        for repository in ("private-repo", "a/b/c", "a b/c", "../x"):
            with self.subTest(repository=repository):
                with self.assertRaises(tc.TrustError):
                    tc.validate_repository(repository)
        for path in ("/abs", "../up", "a/../b", "a/./b", "a b"):
            with self.subTest(path=path):
                with self.assertRaises(tc.TrustError):
                    tc.relative_path(path)
        for depth in ("0", "-1", "x", "1.5"):
            with self.subTest(depth=depth):
                with self.assertRaises(tc.TrustError):
                    tc.fetch_depth(depth)


class AcceptedRevisionTests(unittest.TestCase):
    """A trusted ref is proven, and the proof names why."""

    def test_the_default_branch_head_and_its_ancestors_are_trusted(self) -> None:
        for status in ("identical", "behind"):
            with self.subTest(status=status):
                proof = prove(compare_api(status))
                self.assertEqual(tc.Proof(SHA, f"default-branch:{status}"), proof)

    def test_the_repository_default_branch_is_read_not_assumed(self) -> None:
        api = compare_api("behind", branch="release/v9")
        self.assertEqual("default-branch:behind", prove(api).reason)
        self.assertIn(f"/repos/{REPO}/compare/release/v9...{SHA}", api.calls)

    def test_the_run_commit_is_trusted_without_an_api_call(self) -> None:
        api = StubAPI({})
        proof = prove(api, run_repository=REPO.lower(), run_sha=SHA)
        self.assertEqual(tc.Proof(SHA, "run-commit"), proof)
        self.assertEqual([], api.calls)

    def test_an_admitted_annotated_tag_resolves_to_its_commit(self) -> None:
        api = StubAPI(
            {
                f"/repos/{REPO}/git/ref/tags/v1.4.0": {
                    "object": {"type": "tag", "sha": TAG_OBJECT}
                },
                f"/repos/{REPO}/git/tags/{TAG_OBJECT}": {
                    "object": {"type": "commit", "sha": SHA}
                },
            }
        )
        proof = prove(api, "v1.4.0", tags=("v1.*",))
        self.assertEqual(tc.Proof(SHA, "tag:v1.4.0"), proof)


class CheckoutTests(unittest.TestCase):
    """main(): the proven SHA is fetched, the token stays out of argv."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        self.output = self.workspace / "github_output"
        self.calls: list[tuple[list[str], dict[str, str] | None]] = []
        self.head = SHA

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def fake_run(
        self, command, cwd=None, env=None, check=False, capture_output=False, text=False
    ):
        self.calls.append((list(command), env))
        completed = subprocess.CompletedProcess(command, 0)
        completed.stdout = self.head + "\n"
        return completed

    def run_main(self, api: StubAPI, **env: str) -> int:
        environment = {
            tc.TOKEN_ENV: TOKEN,
            tc.REPOSITORY_ENV: REPO,
            tc.REF_ENV: SHA,
            tc.PATH_ENV: "gate-peer",
            "GITHUB_WORKSPACE": str(self.workspace),
            "GITHUB_OUTPUT": str(self.output),
            "GITHUB_REPOSITORY": "Quantum-L9/Enrichment.Inference.Engine",
            "GITHUB_SHA": OTHER,
            **env,
        }
        with (
            unittest.mock.patch.dict(os.environ, environment, clear=False),
            unittest.mock.patch.object(tc.subprocess, "run", self.fake_run),
        ):
            return tc.main(api)

    def test_a_refused_ref_runs_no_git_and_writes_no_output(self) -> None:
        self.assertEqual(1, self.run_main(compare_api("diverged")))
        self.assertEqual([], self.calls)
        self.assertFalse(self.output.exists())
        self.assertFalse((self.workspace / "gate-peer").exists())

    def test_an_accepted_ref_fetches_exactly_the_proven_commit(self) -> None:
        self.assertEqual(0, self.run_main(compare_api("behind")))
        fetches = [command for command, _ in self.calls if "fetch" in command]
        self.assertEqual(1, len(fetches))
        self.assertEqual(SHA, fetches[0][-1])
        self.assertIn("--no-tags", fetches[0])
        destination = self.workspace / "gate-peer"
        self.assertEqual(
            f"sha={SHA}\nproof=default-branch:behind\npath={destination}\n",
            self.output.read_text(encoding="utf-8"),
        )

    def test_the_token_reaches_only_the_fetch_and_never_argv(self) -> None:
        self.assertEqual(0, self.run_main(compare_api("identical")))
        for command, env in self.calls:
            self.assertNotIn(TOKEN, " ".join(command))
            assert env is not None
            self.assertNotIn(tc.TOKEN_ENV, env)
            headers = [
                value
                for key, value in env.items()
                if key.startswith("GIT_CONFIG_VALUE_")
                and value.startswith("AUTHORIZATION:")
            ]
            if "fetch" in command:
                self.assertTrue(headers, "the fetch must authenticate")
                self.assertNotIn(TOKEN, " ".join(headers))
            else:
                self.assertEqual([], headers)

    def test_a_checkout_that_lands_on_another_commit_fails(self) -> None:
        self.head = OTHER
        self.assertEqual(1, self.run_main(compare_api("identical")))
        self.assertFalse(self.output.exists())

    def test_an_existing_destination_is_never_overwritten(self) -> None:
        (self.workspace / "gate-peer").mkdir()
        self.assertEqual(1, self.run_main(compare_api("identical")))
        self.assertEqual([], [c for c, _ in self.calls if "fetch" in c])


def _steps(document: dict) -> list[dict]:
    return list(document["runs"]["steps"])


class ActionContractTests(unittest.TestCase):
    """The composite has one step: the guarded script, fed only through env."""

    def setUp(self) -> None:
        self.action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))

    def test_the_action_never_calls_actions_checkout(self) -> None:
        for step in _steps(self.action):
            self.assertNotIn("uses", step)

    def test_inputs_reach_the_script_only_through_env(self) -> None:
        (step,) = _steps(self.action)
        self.assertEqual(
            'python3 "${GITHUB_ACTION_PATH}/trusted_checkout.py"', step["run"]
        )
        self.assertNotIn("${{", step["run"])
        names = {
            "token",
            "repository",
            "ref",
            "path",
            "admitted-tags",
            "allow-run-commit",
            "fetch-depth",
        }
        self.assertEqual(names, set(self.action["inputs"]))
        self.assertEqual(
            {f"${{{{ inputs.{name} }}}}" for name in names}, set(step["env"].values())
        )

    def test_outputs_come_from_the_proving_step(self) -> None:
        self.assertEqual(
            {
                "sha": "${{ steps.checkout.outputs.sha }}",
                "proof": "${{ steps.checkout.outputs.proof }}",
                "path": "${{ steps.checkout.outputs.path }}",
            },
            {name: spec["value"] for name, spec in self.action["outputs"].items()},
        )


def _workflow_steps(document: dict) -> list[dict]:
    return [step for job in document["jobs"].values() for step in job.get("steps", [])]


class ConsumerFixtureTests(unittest.TestCase):
    """The consumer fixture: the shape CodeQL flagged in EIE, Gate and Topology.

    The fixture takes a caller-chosen revision, even the pull request head SHA,
    in a workflow_call workflow: the trigger and source CodeQL's
    actions/untrusted-checkout queries look for. CodeQL scans it on this
    repository's pull requests; its sink is actions/checkout's ref or
    repository, and the fixture has none, so the scan stays clean.
    """

    def setUp(self) -> None:
        self.document = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))

    def test_the_fixture_is_callable_only_and_read_only(self) -> None:
        triggers = self.document.get("on", self.document.get(True))
        self.assertEqual({"workflow_call"}, set(triggers))
        self.assertEqual({"contents": "read"}, self.document["permissions"])

    def test_every_checkout_goes_through_the_trusted_checkout_action(self) -> None:
        steps = _workflow_steps(self.document)
        uses = [step["uses"] for step in steps if "uses" in step]
        self.assertTrue(uses)
        for value in uses:
            self.assertEqual("./.github/actions/trusted-checkout", value)

    def test_the_fixture_feeds_the_untrusted_sources_codeql_tracks(self) -> None:
        refs = [
            step["with"]["ref"]
            for step in _workflow_steps(self.document)
            if "uses" in step
        ]
        joined = " ".join(refs)
        self.assertIn("github.event.pull_request.head.sha", joined)
        self.assertIn("inputs.", joined)

    def test_no_step_runs_git_or_gh_on_a_caller_ref(self) -> None:
        for step in _workflow_steps(self.document):
            script = step.get("run", "")
            self.assertIsNone(
                re.search(r"\bgit\s+(fetch|pull|checkout)\b", script), script
            )
            self.assertIsNone(re.search(r"\bgh\s+pr\s+checkout\b", script), script)


if __name__ == "__main__":
    unittest.main()

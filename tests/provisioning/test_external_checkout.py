"""The declared external checkout keeps the read token out of git argv."""

from __future__ import annotations

import contextlib
import http.client
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import target_visibility  # noqa: E402

SCRIPT = ROOT / ".github" / "actions" / "checkout-external" / "checkout.py"
TOKEN = "ghs_test_token_not_a_real_secret"
ODOO_REPOSITORY = "cryptoxdog/IB-Odoo_19"
SDK_REPOSITORY = "Quantum-L9/l9-ci-sdk"


def _load():
    spec = importlib.util.spec_from_file_location("checkout_external", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ExternalCheckoutTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = _load()

    def test_a_missing_declaration_is_a_no_op(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(self.module.load_declaration(Path(tmp)))

    def test_a_required_missing_declaration_fails(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            unittest.mock.patch.dict(os.environ, {self.module.REQUIRED_ENV: "true"}),
        ):
            with self.assertRaises(self.module.CheckoutError):
                self.module.load_declaration(Path(tmp))

    def test_fetch_passes_the_token_only_in_the_fetch_environment(self) -> None:
        calls: list[tuple[list[str], dict[str, str] | None]] = []

        def fake_run(
            command, cwd=None, env=None, check=False, capture_output=False, text=False
        ):
            calls.append((list(command), env))
            completed = subprocess.CompletedProcess(command, 0)
            completed.stdout = "3d7212355cfa7db838807c2f39181cf95473ca76\n"
            return completed

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "odoo-consumer"
            with unittest.mock.patch.object(self.module.subprocess, "run", fake_run):
                self.module.fetch_revision(
                    destination,
                    "cryptoxdog/IB-Odoo_19",
                    "3d7212355cfa7db838807c2f39181cf95473ca76",
                    TOKEN,
                )
        self.assertTrue(calls)
        for command, env in calls:
            self.assertNotIn(TOKEN, " ".join(command))
        fetch = [env for command, env in calls if "fetch" in command]
        self.assertEqual(len(fetch), 1)
        self.assertIsNotNone(fetch[0])
        assert fetch[0] is not None
        self.assertNotIn(self.module.READ_TOKEN_ENV, fetch[0])
        self.assertIn("AUTHORIZATION: basic ", "".join(fetch[0].values()))

    def test_publish_writes_the_path_and_not_the_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handle = Path(tmp) / "env"
            with unittest.mock.patch.dict(os.environ, {"GITHUB_ENV": str(handle)}):
                self.module.publish(
                    "L9_ODOO_CONSUMER", str(Path(tmp) / "odoo-consumer")
                )
            text = handle.read_text(encoding="utf-8")
        self.assertIn("L9_ODOO_CONSUMER=", text)
        self.assertNotIn(TOKEN, text)

    def test_an_out_of_org_repository_uses_the_external_token(self) -> None:
        # A fine-grained token covers one resource owner, so the organization
        # token cannot read cryptoxdog/IB-Odoo_19 (CEG's declared checkout).
        org, external = "placeholder-org", "placeholder-external"
        pick = self.module.token_for
        self.assertEqual(external, pick(ODOO_REPOSITORY, org, external))
        self.assertEqual(org, pick(SDK_REPOSITORY, org, external))
        self.assertEqual(org, pick(SDK_REPOSITORY.lower(), org, external))
        # No external token configured: fall back to the organization token.
        self.assertEqual(org, pick(ODOO_REPOSITORY, org, ""))

    def test_main_fetches_with_the_external_token_and_clears_both(self) -> None:
        fetched: list[str] = []
        seen_env: list[dict[str, str]] = []

        def fake_fetch(destination, repository, revision, token):  # type: ignore[no-untyped-def]
            fetched.append(token)
            seen_env.append(dict(os.environ))

        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / ".l9"
            manifest.mkdir()
            (manifest / "external-checkout.json").write_text(
                json.dumps(
                    {
                        "repository": "cryptoxdog/IB-Odoo_19",
                        "ref": "3d7212355cfa7db838807c2f39181cf95473ca76",
                        "path": "odoo-consumer",
                        "env": "L9_ODOO_CONSUMER",
                    }
                ),
                encoding="utf-8",
            )
            env = {
                self.module.READ_TOKEN_ENV: "placeholder-org",
                self.module.EXTERNAL_TOKEN_ENV: "placeholder-external",
                self.module.WORKSPACE_ENV: tmp,
                "GITHUB_ENV": str(Path(tmp) / "github-env"),
            }
            with (
                unittest.mock.patch.dict(os.environ, env),
                unittest.mock.patch.object(self.module, "fetch_revision", fake_fetch),
                unittest.mock.patch.object(
                    self.module, "may_fetch", lambda *_args: True
                ),
            ):
                self.assertEqual(0, self.module.main())
        self.assertEqual(["placeholder-external"], fetched)
        self.assertNotIn(self.module.READ_TOKEN_ENV, seen_env[0])
        self.assertNotIn(self.module.EXTERNAL_TOKEN_ENV, seen_env[0])

    def test_declaration_rejects_a_path_that_escapes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / ".l9"
            manifest.mkdir()
            (manifest / "external-checkout.json").write_text(
                json.dumps(
                    {
                        "repository": "cryptoxdog/IB-Odoo_19",
                        "ref": "3d7212355cfa7db838807c2f39181cf95473ca76",
                        "path": "../odoo",
                        "env": "L9_ODOO_CONSUMER",
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(self.module.CheckoutError):
                self.module.load_declaration(Path(tmp))


HOST = "example-org/host"
#: A placeholder: this repository is public, so no test names a real private one.
DECLARED = "example-org/withheld-one"
REVISION = "3d7212355cfa7db838807c2f39181cf95473ca76"


def answer(name: str, private: bool) -> tuple[int, object]:
    visibility = "private" if private else "public"
    return 200, {"full_name": name, "private": private, "visibility": visibility}


class PublicRunTests(unittest.TestCase):
    """AGENTS.md section 111: a public run fetches only what is proven public.

    ``main`` runs whole. Only GitHub's answers and the git process are replaced, so
    a git command that would have run is recorded."""

    def setUp(self) -> None:
        self.module = _load()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.workspace = self.root / "workspace"
        (self.workspace / ".l9").mkdir(parents=True)
        (self.workspace / ".l9" / "external-checkout.json").write_text(
            json.dumps(
                {
                    "repository": DECLARED,
                    "ref": REVISION,
                    "path": "external-source",
                    "env": "L9_EXTERNAL_SOURCE",
                }
            ),
            encoding="utf-8",
        )

    def run_main(
        self,
        answers: dict[str, tuple[int, object] | Exception],
        *,
        required: str = "",
    ) -> tuple[int, str, list[list[str]]]:
        commands: list[list[str]] = []
        tokens: list[str] = []

        def github_read(token: str):  # type: ignore[no-untyped-def]
            tokens.append(token)

            def read(repository: str) -> tuple[int, object]:
                found = answers[repository]
                if isinstance(found, Exception):
                    raise found
                return found

            return read

        def git(command, **_kwargs):  # type: ignore[no-untyped-def]
            commands.append(list(command))
            return subprocess.CompletedProcess(command, 0, stdout=REVISION + "\n")

        env = {
            "GITHUB_REPOSITORY": HOST,
            "GITHUB_ENV": str(self.root / "env"),
            "GITHUB_OUTPUT": str(self.root / "output"),
            self.module.READ_TOKEN_ENV: "placeholder-org",
            self.module.EXTERNAL_TOKEN_ENV: "placeholder-external",
            "L9_VISIBILITY_TOKEN": "placeholder-job",
            self.module.WORKSPACE_ENV: str(self.workspace),
            self.module.REQUIRED_ENV: required,
        }
        printed = io.StringIO()
        with (
            unittest.mock.patch.dict(os.environ, env),
            unittest.mock.patch.object(target_visibility, "github_read", github_read),
            unittest.mock.patch.object(self.module.subprocess, "run", git),
            contextlib.redirect_stdout(printed),
            contextlib.redirect_stderr(printed),
        ):
            code = self.module.main()
            self.assertNotIn("L9_VISIBILITY_TOKEN", os.environ)
        self.assertLessEqual(set(tokens), {"placeholder-job"})
        return code, printed.getvalue(), commands

    def written(self, name: str) -> str:
        path = self.root / name
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def assert_withheld(self, result: tuple[int, str, list[list[str]]]) -> None:
        code, printed, commands = result
        self.assertEqual([], commands, "git ran before the refusal")
        self.assertFalse((self.workspace / "external-source").exists())
        self.assertEqual("", self.written("env"), "a later step got a path")
        self.assertEqual("state=withheld\n", self.written("output"))
        self.assertIn("was not fetched", printed)
        for text in (printed, self.written("output")):
            self.assertNotIn("withheld-one", text)
        self.assertEqual(0, code)

    def test_a_public_run_never_fetches_a_private_repository(self) -> None:
        self.assert_withheld(
            self.run_main({HOST: answer(HOST, False), DECLARED: answer(DECLARED, True)})
        )

    def test_what_github_does_not_confirm_is_withheld(self) -> None:
        unproven: dict[str, tuple[int, object] | Exception] = {
            "not found": (404, {"message": "Not Found"}),
            "no answer": (0, None),
            "renamed": answer("example-org/another", False),
            "no private field": (200, {"full_name": DECLARED}),
            "broken read": http.client.IncompleteRead(b""),
        }
        for name, found in unproven.items():
            with self.subTest(name):
                (self.root / "output").unlink(missing_ok=True)
                self.assert_withheld(
                    self.run_main({HOST: answer(HOST, False), DECLARED: found})
                )

    def test_a_host_that_cannot_be_read_counts_as_public(self) -> None:
        self.assert_withheld(
            self.run_main({HOST: (0, None), DECLARED: answer(DECLARED, True)})
        )

    def test_a_required_checkout_that_is_withheld_fails(self) -> None:
        code, printed, commands = self.run_main(
            {HOST: answer(HOST, False), DECLARED: answer(DECLARED, True)},
            required="true",
        )
        self.assertEqual((1, []), (code, commands))
        self.assertIn("::error title=External checkout::", printed)
        self.assertNotIn("withheld-one", printed)

    def test_a_public_run_fetches_a_public_repository(self) -> None:
        code, _printed, commands = self.run_main(
            {HOST: answer(HOST, False), DECLARED: answer(DECLARED, False)}
        )
        self.assertEqual(0, code)
        self.assertTrue(any("fetch" in command for command in commands))
        self.assertIn("L9_EXTERNAL_SOURCE=", self.written("env"))
        self.assertEqual("state=fetched\n", self.written("output"))

    def test_a_private_run_fetches_what_it_declares_and_asks_nothing_about_it(
        self,
    ) -> None:
        # No answer for the declared repository: a read of it would raise KeyError.
        code, printed, commands = self.run_main({HOST: answer(HOST, True)})
        self.assertEqual((0, ""), (code, printed))
        self.assertTrue(any("fetch" in command for command in commands))
        self.assertIn("L9_EXTERNAL_SOURCE=", self.written("env"))

    def test_no_declaration_reads_nothing(self) -> None:
        (self.workspace / ".l9" / "external-checkout.json").unlink()
        self.assertEqual((0, "", []), self.run_main({}))
        self.assertEqual("", self.written("output"))


class WiringTests(unittest.TestCase):
    """Each step that starts checkout.py gives it the job's own token, and the
    verification step is told what was withheld."""

    def steps(self, action: str) -> dict[str, dict]:
        path = ROOT / ".github" / "actions" / action / "action.yml"
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        return {step["id"]: step for step in document["runs"]["steps"]}

    def test_every_caller_passes_the_jobs_own_token(self) -> None:
        found = 0
        for path in (ROOT / ".github").rglob("*.y*ml"):
            for line in path.read_text(encoding="utf-8").splitlines():
                found += "checkout.py" in line and "trusted" not in line
        self.assertEqual(2, found, "a new caller needs the same wiring")
        for action, step in (
            ("checkout-external", "checkout"),
            ("run-repository-verification", "external"),
        ):
            with self.subTest(action):
                env = self.steps(action)[step]["env"]
                self.assertEqual("${{ github.token }}", env["L9_VISIBILITY_TOKEN"])

    def test_the_verification_step_reads_the_state(self) -> None:
        steps = self.steps("run-repository-verification")
        self.assertEqual(
            "${{ steps.external.outputs.state }}",
            steps["verify"]["env"]["L9_EXTERNAL_CHECKOUT_STATE"],
        )
        self.assertNotIn("L9_VISIBILITY_TOKEN", steps["verify"]["env"])


RUNNER = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"


class VerificationResultTests(unittest.TestCase):
    """What run.py says and records when every phase passed."""

    def verify(self, state: str) -> tuple[str, str, Path]:
        spec = importlib.util.spec_from_file_location("l9_verify_external", RUNNER)
        assert spec is not None and spec.loader is not None
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / ".l9").mkdir()
        (root / runner.CONTRACT_PATH).write_text("{}", encoding="utf-8")
        report = root / runner.ANALYZE_REPORT_DIR
        report.mkdir()
        # A record an earlier verification on the same runner left behind.
        (report / runner.EXTERNAL_RECORD_FILE).write_text("{}", encoding="utf-8")
        env = {
            "RUNNER_TEMP": str(root),
            "GITHUB_OUTPUT": str(root / "output"),
            "GITHUB_STEP_SUMMARY": str(root / "summary"),
            "GITHUB_EVENT_NAME": "schedule",
            "L9_REPOSITORY_WORKSPACE": str(root),
            "L9_REPOSITORY_IDENTITY": HOST,
            "L9_VERIFICATION_EVENT": "",
            "L9_EXTERNAL_CHECKOUT_STATE": state,
        }
        printed = io.StringIO()
        with (
            unittest.mock.patch.dict(os.environ, env),
            unittest.mock.patch.multiple(
                runner,
                resolve_enforcement=lambda *_args: runner.REQUIRED_MODE,
                conflict_markers=lambda _workspace: [],
                load_contract=lambda _path: {"facade": "make-v2"},
                classify_contract=lambda _data: runner.CONTRACT_V2,
                verify_v2=lambda *_args: None,
                run_v2=lambda *_args: None,
                declared_test_budget=lambda _data: None,
            ),
            unittest.mock.patch.object(sys, "argv", ["run.py"]),
            contextlib.redirect_stdout(printed),
            contextlib.redirect_stderr(printed),
        ):
            self.assertEqual(0, runner.main())
        summary = root / "summary"
        return (
            printed.getvalue(),
            summary.read_text(encoding="utf-8") if summary.is_file() else "",
            report / runner.EXTERNAL_RECORD_FILE,
        )

    def test_a_withheld_checkout_is_never_called_a_pass(self) -> None:
        printed, summary, record = self.verify("withheld")
        self.assertIn("repository verification: INCOMPLETE (", printed)
        self.assertNotIn("repository verification: PASS", printed)
        self.assertIn("::warning title=Repository verification::", printed)
        self.assertIn("nothing that needs it was verified", summary)
        self.assertEqual({"state": "withheld"}, json.loads(record.read_text()))

    def test_every_other_state_reads_as_before(self) -> None:
        for state in ("", "fetched"):
            with self.subTest(state=state):
                printed, summary, record = self.verify(state)
                self.assertIn("repository verification: PASS (required; v2; ", printed)
                self.assertNotIn("withheld", printed + summary)
                self.assertFalse(record.exists(), "a stale record was kept")


if __name__ == "__main__":
    unittest.main()

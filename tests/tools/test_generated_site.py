"""The generated-site class (docs/generated-site.md), from claim to receipt.

Every case builds a real git repository named ``example-site`` and runs Core's
own judge, verification action, enforcement step or receipt writer on it. npm is
a stub on PATH that records its arguments; no network and no install.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[2]
MARK = "// L9_META: layer=generated_site, role=example, status=generated\n"
MANIFEST = ".l9/generated-manifest.json"
QUALIFICATION = ".l9/site-qualification.json"
REPOSITORY = "Quantum-L9/example-site"
MISSING_REVISION = "0" * 39 + "1"


def load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


site = load("l9_test_generated_site", ROOT / "tools" / "generated_site.py")
guard = load("l9_test_site_guard", ROOT / "tools" / "pr_expense_guard.py")
receipt_tool = load("l9_test_site_receipt", ROOT / "tools" / "analyze_receipt.py")
runner = load(
    "l9_test_site_runner",
    ROOT / ".github" / "actions" / "run-repository-verification" / "run.py",
)
RECEIPT_SCHEMA = json.loads(
    (ROOT / ".l9" / "core-analyze-receipt.schema.json").read_text(encoding="utf-8")
)
QUALIFICATION_JSON_SCHEMA = json.loads(
    (ROOT / ".l9" / "site-qualification.schema.json").read_text(encoding="utf-8")
)
WORKFLOW = yaml.safe_load(
    (ROOT / ".github" / "workflows" / "org-ci.yml").read_text(encoding="utf-8")
)

PACKAGE: dict[str, Any] = {
    "name": "example-site",
    "private": True,
    "type": "module",
    "scripts": {"check": "astro check", "build": "astro build"},
    "dependencies": {"astro": "7.4.14"},
}


def generated_files() -> dict[str, str]:
    """What the generator wrote, ``.l9`` files included."""

    return {
        ".l9/build-sandbox.json": '{"schema": "example"}\n',
        "astro.config.mjs": MARK + "export default {};\n",
        "package.json": json.dumps(PACKAGE) + "\n",
        "package-lock.json": '{"lockfileVersion": 3}\n',
        "public/images/logo.svg": "<svg/>\n",
        "src/lib/config.ts": MARK + "export const name = 'example';\n",
        "src/pages/index.astro": "---\n" + MARK + "---\n<h1>Example</h1>\n",
        "src/styles/global.css": "body { margin: 0; }\n",
        "vercel.json": "{}\n",
    }


#: What the site repository's people keep beside the generated files.
KEPT = {".gitignore": "node_modules/\ndist/\n", "README.md": "# example-site\n"}


def manifest(files: dict[str, str], **changed: Any) -> str:
    digest = site.tree_digest(
        {
            path: text.encode("utf-8")
            for path, text in files.items()
            if not path.startswith(".l9/")
        }
    )
    document = {
        "schema": "website-bot.generated-manifest/v1",
        "clientId": "example",
        "sourceDigest": digest,
        "paths": sorted([*files, MANIFEST]),
        **changed,
    }
    return json.dumps(document, indent=2) + "\n"


class SiteCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.root = self.temp / "example-site"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        settings = ("-c", "commit.gpgsign=false", "-c", "maintenance.auto=false")
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        return subprocess.run(
            ["git", *settings, *identity, "-C", str(self.root), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, files: dict[str, str | None]) -> str:
        for name, text in files.items():
            path = self.root / name
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.git("add", "--force", "--", *files)
        self.git("commit", "-q", "--allow-empty", "-m", "change")
        return self.git("rev-parse", "HEAD")

    def publish(self, files: dict[str, str] | None = None, **changed: Any) -> str:
        """The generator's publication of ``files``, manifest included."""

        files = generated_files() if files is None else files
        return self.commit({**files, **KEPT, MANIFEST: manifest(files, **changed)})

    def judge(self) -> Any:
        return guard.judge(self.root, event="pull_request", scope_resolved=True)

    def refused(self, *fragments: str) -> None:
        """Both of Core's readers refuse the claim, and say why."""

        outcome = site.inspect(self.root)
        self.assertEqual(site.REFUSED, outcome.state, outcome)
        decision = self.judge()
        self.assertEqual("GENERATED_SITE_REFUSED", decision.status)
        self.assertEqual(1, decision.exit_code)
        for fragment in fragments:
            self.assertIn(fragment, "\n".join(outcome.reasons))
            self.assertIn(fragment, "\n".join(decision.findings))


class TreeDigestTests(unittest.TestCase):
    def test_the_generators_vector(self) -> None:
        files = {"src/a.ts": b"x", "a.txt": b"hello\n", "src/B.ts": b""}
        self.assertEqual(
            "1db934d3661ac3e4ffdeb422ac42a13bcaf41d1ca1cd9b38e83921c5386bff5c",
            site.tree_digest(files),
        )

    def test_paths_are_ordered_by_utf16_code_unit(self) -> None:
        # U+1F600 is above U+FF5E as a code point and below it in UTF-16, where
        # it starts with the surrogate U+D83D. JavaScript orders the latter way.
        astral, high = "\U0001f600", "\uff5e"
        self.assertLess(high, astral)
        records = site.record(astral, b"1") + site.record(high, b"2")
        self.assertEqual(
            hashlib.sha256(records).hexdigest(),
            site.tree_digest({high: b"2", astral: b"1"}),
        )


class ClassTests(SiteCase):
    def test_a_published_site_is_in_the_class_and_is_not_zero_tests(self) -> None:
        self.publish()
        self.assertEqual(site.VERIFIED, site.inspect(self.root).state)
        decision = self.judge()
        self.assertEqual("GENERATED_SITE", decision.status)
        self.assertEqual(0, decision.exit_code)
        # The class claims no suite: nothing passed and nothing was selected.
        self.assertFalse(decision.suite_pass)
        self.assertEqual("none", decision.selected_suite)
        self.assertIn("and no test", "\n".join(decision.findings))

    def test_the_dot_l9_files_are_outside_the_digest(self) -> None:
        self.publish()
        self.commit({".l9/build-sandbox.json": '{"schema": "other"}\n'})
        self.assertEqual(site.VERIFIED, site.inspect(self.root).state)

    def test_a_hand_edit_is_refused(self) -> None:
        self.publish()
        self.commit({"src/pages/index.astro": "---\n" + MARK + "---\n<h1>x</h1>\n"})
        self.refused("the generated files are not the published ones")

    def test_a_missing_generated_file_is_refused(self) -> None:
        self.publish()
        self.commit({"src/lib/config.ts": None})
        self.refused("not committed: src/lib/config.ts")

    def test_a_symbolic_link_is_refused(self) -> None:
        self.publish()
        (self.root / "vercel.json").unlink()
        (self.root / "vercel.json").symlink_to("package.json")
        self.commit({"README.md": "x\n"})
        self.git("add", "--", "vercel.json")
        self.git("commit", "-q", "-m", "link")
        self.refused("not regular files: vercel.json")

    def test_a_malformed_manifest_is_refused(self) -> None:
        cases: dict[str, tuple[dict[str, Any], str]] = {
            "no digest": ({"sourceDigest": None}, "sourceDigest is not a sha256"),
            "prefixed": ({"sourceDigest": f"sha256:{'0' * 64}"}, "is not a sha256"),
            "no paths": ({"paths": []}, "non-empty list"),
            "twice": ({"paths": ["vercel.json", "vercel.json"]}, "names a path twice"),
            "escapes": ({"paths": ["../x"]}, "not repository-relative"),
        }
        for name, (changed, reason) in cases.items():
            with self.subTest(name):
                self.publish(**changed)
                self.refused(reason)
        self.commit({MANIFEST: "{"})
        self.refused("is unreadable")

    def test_an_added_file_that_can_change_the_build_is_refused(self) -> None:
        self.publish()
        for path in (
            "src/pages/extra.md",
            "public/robots.txt",
            "public/images/extra.png",
            "api/hello.json",
            ".vercel/project.json",
            "vercel.ts",
            "middleware.ts",
            ".npmrc",
            ".env.production",
            "tsconfig.build.json",
            "yarn.lock",
            "tailwind.config.js",
        ):
            with self.subTest(path):
                self.commit({path: MARK})
                self.refused(f"can change the build: {path}")
                self.commit({path: None})
        self.assertEqual(site.VERIFIED, site.inspect(self.root).state)

    def test_what_people_keep_beside_the_site_is_admitted(self) -> None:
        self.publish()
        self.commit(
            {
                "public/google0123456789abcdef.html": "google-site-verification\n",
                "public/0123456789abcdef0123456789abcdef.txt": "key\n",
                "public/.well-known/security.txt": "Contact: x\n",
                "public/.well-known/assetlinks.json": "[]\n",
                "docs/notes.md": "# notes\n",
                "docs/addresses.csv": "a,b\n",
                ".github/dependabot.yml": "version: 2\n",
                ".env.example": "KEY=\n",
                ".l9/ci.json": '{"schema": "l9.ci-consumer/v1"}\n',
            }
        )
        self.assertEqual(site.VERIFIED, site.inspect(self.root).state)
        self.commit({"public/.well-known/deep/x.txt": "x\n"})
        self.refused("public/.well-known/deep/x.txt")


class FalseClaimTests(SiteCase):
    """A code repository cannot leave its tests behind by claiming the class."""

    def claim(self, files: dict[str, str]) -> None:
        # The strongest claim it can make: its own manifest, digest correct.
        self.publish(files)

    def test_a_library_with_a_correct_manifest_is_refused(self) -> None:
        library = {
            "package.json": json.dumps(
                {"name": "x", "main": "src/index.ts", "scripts": {"build": "tsc"}}
            ),
            "package-lock.json": "{}\n",
            "src/index.ts": "export const add = (a: number, b: number) => a + b;\n",
        }
        self.claim(library)
        self.refused(
            "code without the generator's L9_META line: src/index.ts",
            "package.json is not private",
            "publishes code or a workspace: main",
            "script build is not `astro build`",
        )

    def test_a_python_service_with_a_correct_manifest_is_refused(self) -> None:
        self.claim({**generated_files(), "service/app.py": "print(1)\n"})
        self.refused("code outside the generated site source: service/app.py")

    def test_code_beside_a_real_site_is_refused(self) -> None:
        for path in ("scripts/run.mjs", "lib/x.ts", "tool.py", "Makefile", "go.mod"):
            with self.subTest(path):
                self.publish()
                self.commit({path: MARK})
                self.refused(f"code outside the generated site source: {path}")
                self.commit({path: None})

    def test_a_repository_with_a_contract_is_held_to_it(self) -> None:
        self.publish()
        self.commit({".l9/repo-workflow.json": "{}\n"})
        self.assertEqual(site.NOT_CLAIMED, site.inspect(self.root).state)
        self.assertEqual("ZERO_TESTS", self.judge().status)

    def test_another_manifest_schema_claims_nothing(self) -> None:
        self.publish(schema="website-bot.generated-manifest/v2")
        self.assertEqual("ZERO_TESTS", self.judge().status)

    def test_a_repository_without_the_manifest_is_judged_as_before(self) -> None:
        self.commit({"x.py": "print(1)\n"})
        with unittest.mock.patch.object(guard, "_generated_site") as loaded:
            decision = self.judge()
        loaded.assert_not_called()
        self.assertEqual("ZERO_TESTS", decision.status)
        self.assertEqual(
            ("ZERO_TESTS no bounded nonempty fast selection",), decision.findings
        )


class SiteWithTestsTests(SiteCase):
    def test_a_site_with_a_test_runner_is_judged_as_any_repository(self) -> None:
        cases: dict[str, tuple[dict[str, str], str]] = {
            "test file": ({"src/lib/config.test.ts": MARK}, "src/lib/config.test.ts"),
            "runner config": ({"vitest.config.ts": MARK}, "vitest.config.ts"),
            "dependency": (
                {
                    "package.json": json.dumps(
                        {**PACKAGE, "devDependencies": {"vitest": "5.0.0"}}
                    )
                },
                "runners in package.json: vitest",
            ),
            "script": (
                {
                    "package.json": json.dumps(
                        {
                            **PACKAGE,
                            "scripts": {**PACKAGE["scripts"], "test": "node t.mjs"},
                        }
                    )
                },
                "scripts in package.json: test",
            ),
        }
        for name, (files, reason) in cases.items():
            with self.subTest(name):
                self.publish()
                self.commit(dict(files))
                decision = self.judge()
                self.assertEqual("ZERO_TESTS", decision.status)
                self.assertEqual(1, decision.exit_code)
                self.assertIn(reason, "\n".join(decision.findings))
                self.commit(dict.fromkeys(set(files) - {"package.json"}))

    def test_its_bounded_tests_pass_the_judge_as_anywhere(self) -> None:
        self.publish()
        self.commit(
            {
                "tests/unit/test_links.py": "def test_x():\n    pass\n",
                ".github/workflows/t.yml": (
                    "on: pull_request\njobs:\n  t:\n    runs-on: x\n    steps:\n"
                    "      - run: pytest tests/unit/test_links.py\n"
                ),
            }
        )
        self.assertEqual("BOUNDED_FAST", self.judge().status)

    def test_the_class_hides_no_finding_against_a_workflow(self) -> None:
        self.publish()
        self.commit(
            {
                ".github/workflows/t.yml": (
                    "on: pull_request\njobs:\n  t:\n    runs-on: x\n    steps:\n"
                    "      - run: pytest\n"
                )
            }
        )
        self.assertEqual("FULL_PYTEST", self.judge().status)


NPM = """#!/bin/sh
printf '%s telemetry=%s\\n' "$*" "$ASTRO_TELEMETRY_DISABLED" >> "$NPM_LOG"
[ "$*" != "$NPM_FAIL" ] || { echo "npm stub: $* failed"; exit 7; }
[ "$*" != "run build" ] || { mkdir -p dist/_astro; printf 'page' > dist/index.html; printf 'a' > dist/_astro/a.js; }
"""
DIST_DIGEST = "sha256:" + site.tree_digest({"index.html": b"page", "_astro/a.js": b"a"})
RAN = [
    "ci --ignore-scripts telemetry=1",
    "run check telemetry=1",
    "run build telemetry=1",
]


class VerificationCase(SiteCase):
    def setUp(self) -> None:
        super().setUp()
        binaries = self.temp / "bin"
        binaries.mkdir()
        (binaries / "npm").write_text(NPM, encoding="utf-8")
        (binaries / "npm").chmod(0o755)
        self.log = self.temp / "npm.log"
        self.runner_temp = self.temp / "runner"
        self.runner_temp.mkdir()
        self.summary = self.temp / "summary.md"
        self.summary.touch()
        self.path = f"{binaries}{os.pathsep}{os.environ['PATH']}"
        self.stdout = ""

    def verify(self, mode: str = "required", **extra: str) -> dict[str, str]:
        output = self.temp / "output"
        output.write_text("", encoding="utf-8")
        env = {
            "PATH": self.path,
            "NPM_LOG": str(self.log),
            "NPM_FAIL": "",
            "RUNNER_TEMP": str(self.runner_temp),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "L9_REPOSITORY_WORKSPACE": str(self.root),
            "L9_REPOSITORY_IDENTITY": REPOSITORY,
            "GITHUB_EVENT_NAME": "",
            "L9_VERIFICATION_EVENT": "",
            **extra,
        }
        captured = io.StringIO()
        with (
            unittest.mock.patch.dict(os.environ, env, clear=False),
            unittest.mock.patch.object(runner, "resolve_enforcement", lambda *_: mode),
            contextlib.redirect_stdout(captured),
            contextlib.redirect_stderr(captured),
        ):
            self.assertEqual(0, runner.main())
        self.stdout = captured.getvalue()
        return dict(
            line.split("=", 1)
            for line in output.read_text(encoding="utf-8").splitlines()
        )

    def commands(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()

    def receipt(self, status: str, job: str = "success") -> dict[str, Any]:
        head = self.git("rev-parse", "HEAD")
        env = {
            "RECEIPT_REPOSITORY": REPOSITORY,
            "RECEIPT_REVISION": head,
            "RECEIPT_WORKSPACE": str(self.root),
            "RECEIPT_MATRIX_ID": "org-semgrep",
            "RECEIPT_JOB_STATUS": job,
            "RECEIPT_VERIFY_STATUS": status,
            "RECEIPT_VERIFY_OUTCOME": "success",
            "RECEIPT_VERIFY_MODE": "required",
            "RECEIPT_VERIFY_FAILURE": "none",
            "GITHUB_RUN_ID": "1",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_JOB": "analyze",
            "GITHUB_EVENT_NAME": "pull_request",
            "RUNNER_TEMP": str(self.runner_temp),
        }
        receipt = receipt_tool.build(env, self.temp / "receipt", None)
        jsonschema.validate(receipt, RECEIPT_SCHEMA)
        self.assertEqual([], receipt_tool.validate(receipt))
        return receipt


class VerificationTests(VerificationCase):
    def test_a_site_installs_checks_and_builds_and_is_not_called_a_pass(self) -> None:
        self.publish()
        for mode in ("required", "migration"):
            with self.subTest(mode):
                self.log.unlink(missing_ok=True)
                outputs = self.verify(mode)
                self.assertEqual(
                    {
                        "present": "false",
                        "status": "generated_site",
                        "contract-mode": mode,
                        "contract-version": "absent",
                        "failure-kind": "none",
                    },
                    outputs,
                )
                self.assertEqual(RAN, self.commands())
                self.assertIn("repository verification: GENERATED_SITE", self.stdout)
                self.assertNotIn("PASS", self.stdout)

    def test_the_receipt_says_what_ran_and_claims_no_test(self) -> None:
        self.publish()
        self.verify()
        receipt = self.receipt("generated_site")
        self.assertEqual(
            [
                ("integrity", "pass"),
                ("setup", "pass"),
                ("check", "pass"),
                ("build", "pass"),
            ],
            [(entry["phase"], entry["status"]) for entry in receipt["phases"]],
        )
        suite = receipt["selected_suite"]
        self.assertEqual("generated_site", suite["action"])
        self.assertIn("integrity, setup, check, build", suite["reason"])
        self.assertIn("qualification receipt absent", suite["reason"])
        self.assertEqual("incomplete", receipt["verdict"]["result"])
        self.assertEqual(
            "generated_site", receipt["verdict"]["repository_verification"]
        )
        rows = {row["id"]: row for row in receipt["obligations"]}
        self.assertEqual("unknown", rows["tests_passed"]["status"])
        self.assertEqual(receipt_tool.NO_TEST_SUITE, rows["tests_passed"]["detail"])

    def test_a_receipt_that_calls_the_site_a_pass_is_invalid(self) -> None:
        self.publish()
        self.verify()
        receipt = self.receipt("generated_site")
        for row in receipt["obligations"]:
            row["status"] = "satisfied"
        receipt["verdict"]["result"] = "pass"
        self.assertTrue(
            any("holds no test suite" in p for p in receipt_tool.validate(receipt))
        )
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(receipt, RECEIPT_SCHEMA)

    def test_a_refused_claim_fails_and_runs_nothing(self) -> None:
        self.publish()
        self.commit({"vercel.json": '{"x": 1}\n'})
        for mode in ("required", "migration"):
            with self.subTest(mode):
                outputs = self.verify(mode)
                self.assertEqual("fail", outputs["status"])
                self.assertEqual("contract", outputs["failure-kind"])
                self.assertEqual([], self.commands())
                self.assertIn("::error title=Generated site refused::", self.stdout)
        phases = self.receipt("fail", job="failure")["phases"]
        self.assertEqual(
            ["fail", "not_run", "not_run", "not_run"], [p["status"] for p in phases]
        )

    def test_a_failing_command_fails_and_stops(self) -> None:
        self.publish()
        outputs = self.verify(NPM_FAIL="run check")
        self.assertEqual("fail", outputs["status"])
        self.assertEqual("command", outputs["failure-kind"])
        self.assertEqual(RAN[:2], self.commands())
        named = json.loads(
            (self.runner_temp / runner.FAILURE_SIDECAR).read_text(encoding="utf-8")
        )
        self.assertEqual(("check", "npm run check"), (named["phase"], named["command"]))
        phases = self.receipt("fail", job="failure")["phases"]
        self.assertEqual(
            ["pass", "pass", "fail", "not_run"], [p["status"] for p in phases]
        )

    def test_a_site_with_tests_gets_the_ordinary_answer(self) -> None:
        self.publish()
        self.commit({"src/lib/config.test.ts": MARK})
        for mode, status in (("required", "fail"), ("migration", "not_applicable")):
            with self.subTest(mode):
                self.assertEqual(status, self.verify(mode)["status"])
                self.assertEqual([], self.commands())

    def test_the_claim_never_replaces_a_contract_the_change_deletes(self) -> None:
        self.commit({".l9/repo-workflow.json": '{"schema_version": 1}\n'})
        base = self.git("rev-parse", "HEAD")
        self.publish()
        self.commit({".l9/repo-workflow.json": None})
        event = self.temp / "event.json"
        for revision, kind in (
            (base, "contract"),
            (MISSING_REVISION, "infrastructure"),
        ):
            payload = {"pull_request": {"base": {"sha": revision}, "head": {"sha": ""}}}
            event.write_text(json.dumps(payload), encoding="utf-8")
            with self.subTest(kind):
                outputs = self.verify(
                    GITHUB_EVENT_NAME="pull_request", GITHUB_EVENT_PATH=str(event)
                )
                self.assertEqual("fail", outputs["status"])
                self.assertEqual(kind, outputs["failure-kind"])
                self.assertEqual([], self.commands())


class QualificationTests(VerificationCase):
    def qualification(self, **changed: Any) -> dict[str, Any]:
        document = json.loads((self.root / MANIFEST).read_text(encoding="utf-8"))
        return {
            "schema": "l9.site-qualification/v1",
            "source_digest": document["sourceDigest"],
            "dist_digest": DIST_DIGEST,
            "artifact_manifest_sha256": "a" * 64,
            "compiler_version": "0.25.0",
            "authority_revision": "b" * 40,
            "node_version": "22.24.0",
            **changed,
        }

    def reported(self, text: str) -> str:
        self.commit({QUALIFICATION: text})
        # Reported, never blocking.
        self.assertEqual("generated_site", self.verify()["status"])
        reason = self.receipt("generated_site")["selected_suite"]["reason"]
        assert isinstance(reason, str)
        return reason

    def test_an_equal_dist_is_reported(self) -> None:
        self.publish()
        reason = self.reported(json.dumps(self.qualification()))
        self.assertIn("dist is the qualified one, byte for byte", reason)
        self.assertNotIn("::warning", self.stdout)

    def test_a_different_dist_is_a_warning(self) -> None:
        self.publish()
        other = json.dumps(self.qualification(dist_digest=f"sha256:{'0' * 64}"))
        self.assertIn("dist differs from the qualified one", self.reported(other))
        self.assertIn("::warning title=Generated site::", self.stdout)

    def test_a_receipt_that_cannot_be_compared_says_so(self) -> None:
        self.publish()
        cases = {
            "{": "unreadable",
            json.dumps(self.qualification(extra="x")): "fields are not exactly",
            json.dumps(self.qualification(dist_digest="0" * 64)): "dist_digest is not",
            json.dumps(self.qualification(source_digest="0" * 64)): "another source",
        }
        for text, reason in cases.items():
            with self.subTest(reason):
                self.assertIn("receipt not compared", self.reported(text))
                self.assertIn(reason, self.stdout)

    def test_the_schema_and_the_reader_state_one_shape(self) -> None:
        self.publish()
        jsonschema.Draft202012Validator.check_schema(QUALIFICATION_JSON_SCHEMA)
        jsonschema.validate(self.qualification(), QUALIFICATION_JSON_SCHEMA)
        properties = QUALIFICATION_JSON_SCHEMA["properties"]
        self.assertEqual(set(site.QUALIFICATION_FIELDS), set(properties))
        self.assertEqual(set(properties), set(QUALIFICATION_JSON_SCHEMA["required"]))
        for name, rule in site.QUALIFICATION_FIELDS.items():
            stated = properties[name]
            pattern = (
                f"^{re.escape(stated['const'])}$" if "const" in stated else None
            ) or stated["pattern"]
            self.assertEqual(pattern, f"^{rule.pattern}$", name)


class EnforcementTests(unittest.TestCase):
    def enforce(self, mode: str, status: str) -> subprocess.CompletedProcess[str]:
        steps = WORKFLOW["jobs"]["analyze"]["steps"]
        script = next(
            step["run"]
            for step in steps
            if step.get("name") == "Enforce repository verification"
        )
        with tempfile.TemporaryDirectory() as directory:
            return subprocess.run(
                ["bash", "-c", script],
                cwd=directory,
                env={
                    "PATH": os.environ["PATH"],
                    "RUNNER_TEMP": directory,
                    "REPOSITORY_VERIFY_MODE": mode,
                    "REPOSITORY_VERIFY_STATUS": status,
                    "REPOSITORY_VERIFY_FAILURE": "none",
                },
                capture_output=True,
                text=True,
                check=False,
            )

    def test_the_required_check_accepts_the_class_by_its_own_name(self) -> None:
        for mode in ("required", "migration"):
            with self.subTest(mode):
                completed = self.enforce(mode, "generated_site")
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertIn("generated_site (no test suite exists", completed.stdout)

    def test_nothing_else_is_newly_accepted(self) -> None:
        for mode, status in (
            ("required", "not_applicable"),
            ("required", "fail"),
            ("unresolved", "generated_site"),
            ("", ""),
        ):
            with self.subTest(mode=mode, status=status):
                self.assertNotEqual(0, self.enforce(mode, status).returncode)


class CheckoutArgumentTests(unittest.TestCase):
    """The command line takes a directory that holds a git repository and
    nothing else: an option-shaped, missing or non-repository argument never
    reaches git or the manifest read."""

    def refused(self, argument: str) -> None:
        out = io.StringIO()
        with unittest.mock.patch.object(site, "inspect") as inspect:
            with contextlib.redirect_stdout(out):
                self.assertEqual(2, site.main([argument]))
        inspect.assert_not_called()
        self.assertIn("refused", out.getvalue())

    def test_an_option_shaped_argument_is_refused(self) -> None:
        self.refused("--upload-pack=touch /tmp/x")

    def test_a_missing_directory_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.refused(str(Path(tmp) / "absent"))

    def test_a_directory_without_a_repository_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.refused(tmp)

    def test_a_file_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "file"
            target.write_text("x", encoding="utf-8")
            self.refused(str(target))

    def test_a_repository_is_resolved_to_an_absolute_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            self.assertEqual(Path(tmp).resolve(), site._checkout(tmp))


if __name__ == "__main__":
    unittest.main()

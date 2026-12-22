"""tools/leg_evidence.py: what a nightly leg shows about lint and the Gate SDK."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import jsonschema

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "leg_evidence", ROOT / "tools/leg_evidence.py"
)
assert SPEC and SPEC.loader
leg = importlib.util.module_from_spec(SPEC)
sys.modules["leg_evidence"] = leg
SPEC.loader.exec_module(leg)

SCHEMA = json.loads((ROOT / ".l9/core-leg-evidence.schema.json").read_text("utf-8"))
REVISION = "a" * 40
RELEASE = {"tag": "v1.3.4", "commit": "5" * 40}
LOCK = (
    '[[package]]\nname = "constellation-node-sdk"\nversion = "{v}"\n'
    'source = {{ git = "https://github.com/Quantum-L9/Gate_SDK.git?tag=v1#{c}" }}\n'
)
DECLARES = '[project]\nname = "x"\ndependencies = ["constellation-node-sdk"]\n'


class Case(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.workspace = self.root / "consumer"
        self.workspace.mkdir()
        self.receipt = self.root / "receipt"
        self.receipt.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.git("init", "-q")

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.workspace, check=True)

    def files(self, **contents: str) -> None:
        self.write({k.replace("__", "/"): v for k, v in contents.items()})

    def write(self, contents: dict[str, str]) -> None:
        for name, text in contents.items():
            path = self.workspace / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            self.git("add", "--", name)

    def commit(self) -> None:
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")

    def tool(self, name: str, code: int) -> None:
        path = self.bin / name
        path.write_text(
            f"#!/bin/sh\necho {name} \"$PWD\" >> '{self.root}/ran'\nexit {code}\n"
        )
        path.chmod(0o755)

    def lint(self, recipe: str, **contents: str) -> dict[str, Any]:
        self.write(
            {"Makefile": "check:\n" + "".join(f"\t{x}\n" for x in recipe.split("\n"))}
        )
        self.files(**contents)
        self.commit()
        path = f"{self.bin}{os.pathsep}{os.environ['PATH']}"
        with mock.patch.dict(os.environ, {"PATH": path}):
            return dict(leg.lint_facts(self.workspace))


class LintTests(Case):
    def test_lint_and_types_are_recorded_apart(self) -> None:
        self.tool("ruff", 0)
        self.tool("mypy", 1)
        facts = self.lint("@ruff check .\n@ruff format --check .\n@mypy src")
        self.assertEqual("known", facts["status"])
        self.assertEqual([0, 0], [c["exit"] for c in facts["commands"]])
        self.assertEqual(["mypy src"], facts["not_lint"])
        self.assertNotIn("mypy", (self.root / "ran").read_text("utf-8"))
        self.assertIs(False, facts["workspace_changed"])

    def test_a_lint_failure_is_recorded_whatever_the_types_do(self) -> None:
        self.tool("ruff", 1)
        self.assertEqual(
            [1], [c["exit"] for c in self.lint("ruff check .\nmypy .")["commands"]]
        )

    def test_a_failure_the_recipe_ignores_is_still_a_failure(self) -> None:
        self.tool("ruff", 1)
        self.assertEqual(
            [1], [c["exit"] for c in self.lint("-ruff check .")["commands"]]
        )

    def test_a_subdirectory_is_kept(self) -> None:
        # Constellation.Gate: from the root the same command exits 1 or 2.
        self.tool("ruff", 0)
        facts = self.lint("@cd gate && ruff check src && mypy src", gate__a="x")
        self.assertEqual(["gate"], [c["cwd"] for c in facts["commands"]])
        self.assertIn(f"{self.workspace}/gate", (self.root / "ran").read_text("utf-8"))

    def test_a_package_script_is_resolved(self) -> None:
        self.tool("eslint", 0)
        scripts = {"scripts": {"lint": "npm run js && tsc --noEmit", "js": "eslint ."}}
        self.write({"package.json": json.dumps(scripts)})
        facts = self.lint("npm run lint")
        self.assertEqual([["eslint", "."]], [c["argv"] for c in facts["commands"]])
        self.assertEqual(["tsc --noEmit"], facts["not_lint"])

    def test_a_linter_that_cannot_be_isolated_is_unmeasured(self) -> None:
        for recipe in (
            "ruff check . || true",
            "if true; then ruff check .; fi",
            'bash -c "ruff check ."',
            "git ls-files | xargs ruff check",
        ):
            with self.subTest(recipe=recipe):
                self.setUp()
                facts = self.lint(recipe)
                self.assertEqual("unknown", facts["status"])
                self.assertIn("ruff runs inside", facts["reason"])

    def test_no_check_target_is_unmeasured_and_no_linter_is_an_empty_list(self) -> None:
        self.assertEqual([], self.lint("mypy .")["commands"])
        (self.workspace / "Makefile").write_text("all:\n")
        self.assertEqual("unknown", leg.lint_facts(self.workspace)["status"])

    def test_a_changed_workspace_is_named(self) -> None:
        self.tool("ruff", 1)
        self.lint("ruff check .")
        (self.workspace / "left-by-a-test.py").write_text("x")
        self.assertIs(True, leg._changed(self.workspace))

    def test_a_tool_that_is_missing_has_no_exit_code(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            facts = self.lint("./missing/prettier --check .")
        self.assertEqual([None], [c["exit"] for c in facts["commands"]])

    def test_only_commands_that_check_are_lint(self) -> None:
        for line, tool in (
            (".venv/bin/ruff check .", "ruff"),
            ("python3 -m ruff format --check .", "ruff"),
            ("uv run --frozen ruff check .", "ruff"),
            ("A=1 npx biome ci .", "biome"),
            ("ruff format .", None),
            ("ruff check . --fix", None),
            ("biome check --write .", None),
            ("eslint . --fix", None),
            ("pip install ruff", None),
        ):
            with self.subTest(line=line):
                self.assertEqual(tool, leg.lint_tool(line.split()))


class DependencyTests(Case):
    def status(self, **contents: str) -> dict[str, Any]:
        self.files(**contents)
        return dict(leg.dependency_facts(self.workspace))

    def test_every_way_to_declare_it(self) -> None:
        for text in (
            DECLARES,
            '[project.optional-dependencies]\nx = ["constellation_node_sdk==1.3.4"]\n',
            '[dependency-groups]\ndev = ["Constellation-Node-SDK>=1"]\n',
            '[tool.poetry.dependencies]\nconstellation-node-sdk = "1.3.4"\n',
        ):
            with self.subTest(text=text):
                self.write({"pyproject.toml": text})
                self.assertEqual(
                    "declared", leg.dependency_facts(self.workspace)["status"]
                )
        self.write(
            {"pyproject.toml": "", "requirements.txt": "constellation-node-sdk\n"}
        )
        self.assertEqual("declared", leg.dependency_facts(self.workspace)["status"])

    def test_a_copy_is_not_a_dependency(self) -> None:
        self.write({
            "tests/fixtures/pyproject.toml": DECLARES,
            "specimens/a/requirements.txt": "constellation-node-sdk\n",
            "pyproject.toml": '[project]\nname = "x"\ndependencies = ["constellation-node-sdk-extra"]\n',
        })  # fmt: skip
        self.assertEqual("none", leg.dependency_facts(self.workspace)["status"])

    def test_an_unreadable_manifest_is_never_none(self) -> None:
        facts = self.status(**{"pyproject.toml": "[project\n"})
        self.assertEqual("unreadable", facts["status"])
        self.assertIn("pyproject.toml", facts["reason"])

    def test_the_sdk_itself_defines_it(self) -> None:
        facts = self.status(
            **{"pyproject.toml": '[project]\nname = "constellation-node-sdk"\n'}
        )
        self.assertEqual("defines", facts["status"])

    def locked(self, requirement: str, lock: str | None = None) -> dict[str, Any]:
        (self.workspace / "uv.lock").unlink(missing_ok=True)
        if lock is not None:
            (self.workspace / "uv.lock").write_text(lock)
        entry = {"path": "pyproject.toml", "requirement": requirement}
        return dict(leg.locked_facts(self.workspace, [entry]))

    def test_the_lock_wins_and_an_exact_pin_stands_in_for_one(self) -> None:
        name = "constellation-node-sdk"
        got = self.locked(name, LOCK.format(v="1.3.3", c="c" * 40))
        self.assertEqual(("1.3.3", "c" * 40), (got["version"], got["commit"]))
        self.assertEqual("1.3.4", self.locked(f"{name}==1.3.4")["version"])
        self.assertEqual(
            "1.3.4", self.locked(f"{name} @ git+https://x@v1.3.4")["version"]
        )
        self.assertEqual(
            "d" * 40, self.locked(f"{name} @ git+https://x@{'d' * 40}")["commit"]
        )

    def test_a_floating_reference_is_not_a_version(self) -> None:
        for requirement in (
            "constellation-node-sdk @ git+https://x@v1",
            "constellation-node-sdk>=1.3.4",
        ):
            got = self.locked(requirement)
            self.assertEqual((None, None), (got["version"], got["commit"]))
            self.assertIn("no exact pin", got["reason"])

    def test_a_release_that_was_not_read_is_unknown(self) -> None:
        path = self.root / "release.json"
        for text in ('{"tag": "", "commit": ""}', "", '{"tag": "v1", "commit": "x"}'):
            path.write_text(text)
            self.assertIsNone(leg.release_facts(path)["version"])
        path.write_text(json.dumps(RELEASE))
        self.assertEqual("1.3.4", leg.release_facts(path)["version"])


class PacketTestTests(Case):
    def session(self, items: list[str], root: str = "", **outcomes: Any) -> None:
        line = {
            "schema": "l9.analyze-pytest-session/v2", "role": "session",
            "rootdir": str(self.workspace / root), "items": items,
            "collection_errors": outcomes.pop("collection_errors", 0),
            "outcomes": {"failed": [], "errored": [], "skipped": [], **outcomes},
        }  # fmt: skip
        with (self.receipt / "pytest-sessions-test.jsonl").open("a") as out:
            out.write(json.dumps(line) + "\n")

    def facts(self) -> dict[str, Any]:
        self.write({
            "g/tests/test_a.py": "from constellation_node_sdk import TransportPacket\n",
            "g/tests/test_b.py": "    import constellation_node_sdk.x\n",
            "g/tests/test_c.py": "# constellation_node_sdk is not imported\n",
        })  # fmt: skip
        return dict(leg.packet_test_facts(self.workspace, self.receipt))

    def test_only_tests_that_import_the_sdk_count(self) -> None:
        self.session(
            ["tests/test_a.py::one", "tests/test_a.py::two", "tests/test_c.py::x"],
            "g", failed=["tests/test_c.py::x"], skipped=["tests/test_a.py::two"],
        )  # fmt: skip
        facts = self.facts()
        self.assertEqual(
            ("known", 1, 0, 1, ["g/tests/test_b.py"]),
            tuple(
                facts[k]
                for k in ("status", "executed", "failed", "skipped", "files_not_run")
            ),
        )

    def test_a_failure_or_error_counts(self) -> None:
        self.session(["tests/test_a.py::one", "tests/test_b.py::x"], "g",
                     failed=["tests/test_a.py::one"], errored=["tests/test_b.py::x"])  # fmt: skip
        self.assertEqual(2, self.facts()["failed"])

    def test_no_session_or_a_partial_one_is_unknown(self) -> None:
        self.assertEqual("unknown", self.facts()["status"])
        self.session(["tests/test_a.py::one"], "g", collection_errors=1)
        self.assertIn("no full outcome list", self.facts()["reason"])


class DocumentTests(Case):
    def test_the_document_matches_its_schema_and_names_no_machine_path(self) -> None:
        self.tool("ruff", 0)
        self.write(
            {"pyproject.toml": DECLARES, "uv.lock": LOCK.format(v="1.3.4", c="5" * 40)}
        )
        self.lint(f"{self.workspace}/../bin/ruff check .")
        release, output = (
            self.root / "release.json",
            self.root / "out/leg-evidence.json",
        )
        release.write_text(json.dumps(RELEASE))
        with contextlib.redirect_stdout(io.StringIO()):
            code = leg.main(["record", "--workspace", str(self.workspace),
                "--receipt", str(self.receipt), "--repository", "Quantum-L9/x",
                "--revision", REVISION, "--run-id", "7", "--attempt", "1",
                "--release", str(release), "--output", str(output)])  # fmt: skip
        self.assertEqual(0, code)
        text = output.read_text("utf-8")
        document = json.loads(text)
        jsonschema.Draft202012Validator(SCHEMA).validate(document)
        self.assertNotIn(str(self.workspace), text)
        self.assertEqual("1.3.4", document["gate_sdk"]["locked"]["version"])

    def test_a_repository_without_the_sdk_still_has_a_whole_document(self) -> None:
        facts = leg.gate_sdk_facts(self.workspace, self.receipt, None)
        self.assertEqual("none", facts["dependency"]["status"])
        schema = SCHEMA["properties"]["gate_sdk"]
        jsonschema.Draft202012Validator(schema).validate(facts)


class ProjectTests(Case):
    def run_project(self, sdk: str) -> tuple[str, list[str]]:
        plan = {
            "include": [
                {
                    "repository": "Quantum-L9/x",
                    "revision": REVISION,
                    "slug": "quantum-l9-x",
                }
            ]
        }
        evidence = self.root / "evidence/l9-core-leg-evidence-7-1-a"
        evidence.mkdir(parents=True, exist_ok=True)
        document = {
            "repository": "Quantum-L9/x",
            "revision": REVISION,
            "run_id": "7",
            "run_attempt": 1,
        }
        (evidence / leg.FILE).write_text(json.dumps(document))
        (self.root / "plan.json").write_text(json.dumps(plan))
        tool = self.bin / "l9-ci"
        tool.write_text("#!/bin/sh\n" + sdk)
        tool.chmod(0o755)
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}),
            contextlib.redirect_stdout(out),
        ):
            code = leg.main(["project", "--plan", str(self.root / "plan.json"),
                "--evidence", str(self.root / "evidence"), "--sdk", str(tool),
                "--observations", str(self.root / "observations"),
                "--configuration-digest", "c" * 64])  # fmt: skip
        self.assertEqual(0, code)
        found = sorted(str(p.relative_to(self.root / "observations"))
                       for p in (self.root / "observations").rglob("*.json"))  # fmt: skip
        return out.getvalue(), found

    def test_an_sdk_without_the_projector_projects_nothing(self) -> None:
        text, found = self.run_project("exit 2\n")
        self.assertIn("cannot project it yet", text)
        self.assertEqual([], found)

    def test_one_observation_per_check_beside_the_tests_one(self) -> None:
        write = 'while [ $# -gt 0 ]; do [ "$1" = --output ] && echo "{}" > "$2"; shift; done\n'
        text, found = self.run_project(write)
        self.assertIn("3 projected, 0 refused", text)
        directory = "l9-assurance-observations-shadow-fullsuite-quantum-l9-x-1"
        self.assertEqual(
            [
                f"{directory}/{n}.observation.json"
                for n in ("gate-sdk-alignment", "lint", "transport-packet")
            ],
            found,
        )

    def test_a_refusal_is_named_and_leaves_no_file(self) -> None:
        text, found = self.run_project(
            '[ "$3" = --help ] || { echo no >&2; exit 5; }\n'
        )
        self.assertIn("quantum-l9-x l9.lint refused: no", text)
        self.assertEqual([], found)


if __name__ == "__main__":
    unittest.main()

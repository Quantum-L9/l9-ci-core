"""Structure of ``release-tag.yml``, the runner of the one Core release writer.

The workflow may only run ``docs/release/tag-and-release.sh``. It must not
become a second writer of the ``vX.Y.Z`` namespace, must not run for anything
but a manual dispatch on main, and must not hand the validation suite a token.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "release-tag.yml"
VALIDATION = ROOT / ".github" / "workflows" / "release-validation.yml"
SCRIPT = ROOT / "docs" / "release" / "tag-and-release.sh"


def load(path: Path) -> dict[Any, Any]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


class ReleaseTagWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.document = load(WORKFLOW)
        self.jobs = self.document["jobs"]

    def test_only_a_manual_dispatch_starts_it_and_the_default_writes_nothing(
        self,
    ) -> None:
        triggers = self.document[True]  # YAML 1.1 reads the key `on` as True
        self.assertEqual(["workflow_dispatch"], list(triggers))
        inputs = triggers["workflow_dispatch"]["inputs"]
        self.assertEqual({"version", "commit", "dry-run"}, set(inputs))
        self.assertTrue(inputs["version"]["required"])
        self.assertTrue(inputs["commit"]["required"])
        self.assertIs(True, inputs["dry-run"]["default"])

    def test_it_releases_only_from_main(self) -> None:
        self.assertIn("refs/heads/main", self.jobs["release"]["if"])
        guard = self.jobs["release"]["steps"][1]["run"]
        self.assertIn("^[0-9a-f]{40}$", guard)
        self.assertIn("merge-base --is-ancestor", guard)

    def test_each_write_scope_sits_in_the_job_that_needs_it(self) -> None:
        self.assertEqual({"contents": "read"}, self.document["permissions"])
        self.assertEqual({"contents": "write"}, self.jobs["release"]["permissions"])
        self.assertEqual(
            {"actions": "write", "contents": "read"},
            self.jobs["attest"]["permissions"],
        )

    def test_the_token_reaches_only_the_writer_step(self) -> None:
        checkout, *steps = self.jobs["release"]["steps"]
        self.assertIs(False, checkout["with"]["persist-credentials"])
        holders = [
            step["name"] for step in steps if "github.token" in yaml.safe_dump(step)
        ]
        self.assertEqual(["Run the authorized release writer"], holders)

    def test_it_runs_the_authorized_writer_and_mutates_no_ref_itself(self) -> None:
        runs = "\n".join(
            step.get("run", "") for job in self.jobs.values() for step in job["steps"]
        )
        self.assertEqual(1, runs.count("docs/release/tag-and-release.sh"))
        for primitive in ("git tag", "git push", "git/refs", "gh release"):
            self.assertNotIn(primitive, runs)

    def test_a_real_release_starts_its_attestation(self) -> None:
        attest = self.jobs["attest"]
        self.assertEqual("release", attest["needs"])
        self.assertIn("!inputs.dry-run", attest["if"])
        self.assertIn("release-validation.yml", attest["steps"][0]["run"])

    def test_the_attestation_installs_what_the_suite_needs_first(self) -> None:
        steps = load(VALIDATION)["jobs"]["validate"]["steps"]
        names = [step["name"] for step in steps]
        validate = names.index("Validate immutable Core release")
        self.assertLess(names.index("Set up Python"), validate)
        self.assertIn("make setup", steps[validate - 1]["run"])


class ReleaseScriptBehaviorTests(unittest.TestCase):
    """The real script against a throwaway origin with a stand-in validator."""

    def run_script(self, dry_run: str) -> tuple[subprocess.CompletedProcess[str], Path]:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        origin, clone = base / "origin.git", base / "clone"
        git(base, "init", "--quiet", "--bare", "-b", "main", str(origin))
        git(base, "clone", "--quiet", str(origin), str(clone))
        git(clone, "config", "user.name", "t")
        git(clone, "config", "user.email", "t@example.invalid")
        git(clone, "checkout", "--quiet", "-B", "main")
        validator = clone / ".github/actions/validate-release/validate_release.py"
        for path, text in (
            (clone / ".l9/repo-spec.yaml", "metadata:\n  version: 9.9.9\n"),
            (clone / "docs/release/RELEASE_NOTES_v9.9.9.md", "notes\n"),
            (
                validator,
                "import os, sys\n"
                "leaked = {'GH_TOKEN', 'GITHUB_TOKEN'} & set(os.environ)\n"
                "sys.exit(f'token reached the suite: {leaked}' if leaked else 0)\n",
            ),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git(clone, "add", "--all")
        git(clone, "commit", "--quiet", "-m", "release")
        git(clone, "push", "--quiet", "origin", "main")
        # A gh that cannot reach GitHub: `release view` says the Release exists.
        tools = base / "bin"
        tools.mkdir()
        (tools / "gh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (tools / "gh").chmod(0o755)
        result = subprocess.run(
            ["bash", str(SCRIPT), "9.9.9"],
            cwd=clone,
            check=False,
            capture_output=True,
            text=True,
            env={
                "PATH": f"{tools}:/usr/local/bin:/usr/bin:/bin",
                "HOME": str(base),
                "TMPDIR": str(base),
                "GH_TOKEN": "placeholder",
                "GITHUB_TOKEN": "placeholder",
                "DRY_RUN": dry_run,
            },
        )
        return result, origin

    def test_a_dry_run_passes_the_preflight_and_writes_no_tag(self) -> None:
        result, origin = self.run_script("1")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Preflight passed", result.stdout)
        self.assertEqual("", git(origin, "tag", "--list"))

    def test_a_release_pushes_one_annotated_tag_and_hides_the_token(self) -> None:
        result, origin = self.run_script("0")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual("v9.9.9", git(origin, "tag", "--list"))
        self.assertEqual("tag", git(origin, "cat-file", "-t", "v9.9.9"))


if __name__ == "__main__":
    unittest.main()

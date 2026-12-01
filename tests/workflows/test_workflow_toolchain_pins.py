"""Workflows must not carry an uncoupled or unlocked toolchain pin.

Two failures of the same shape live in workflow YAML, and neither is visible
from the action directories that own the pins:

* an inline ``pytest==X`` literal that no test compares to the lock. One was
  born at ``8.4.2`` in the very commit that bumped the consumer pin to
  ``9.1.1`` (ade33c3) and sat two majors adrift because nothing looked at it.
* a raw ``pip install "semgrep==X"``, which pins one package and lets pip
  re-resolve the rest of the closure per run — the hazard
  ``.github/actions/install-semgrep`` exists to refuse. It is especially easy
  to miss because Semgrep is then executed as a PATH-resolved subprocess of
  the SDK, so it never appears as a bare name in any workflow while still
  being an unlocked runtime dependency.

These scan every workflow rather than naming the offenders, so the next one
cannot be introduced uncoupled either.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
LOCK = ROOT / ".github" / "actions" / "install-consumer-ci" / "toolchain-lock.json"

# AGENTS.md §58: Core's locked install-semgrep action, by `$/` at the workflow's
# own commit (the same commit that supplies invoke-sdk).
LOCKED_SEMGREP_ACTION = "uses: $/.github/actions/install-semgrep\n"


def workflow_sources() -> list[Path]:
    """Both spellings: GitHub loads a workflow from .yml or .yaml."""
    return sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])


sys.path.insert(0, str(ROOT / "tools"))
from promotion_canary import BASE_BEGIN, BASE_END  # noqa: E402

CANARY = WORKFLOWS / "promotion-canary.yml"


def head_lines(path: Path) -> list[tuple[int, str]]:
    """``significant_lines`` without the canary's base pins leg.

    The canary's base leg is ``origin/main``'s org-ci.yml, rendered verbatim
    so the canary can compare the PR's pins against main's; while a lock
    version changes it must still carry main's version. Every other line of
    every workflow, the canary's head legs included, binds to the lock.
    """
    lines = significant_lines(path)
    if path != CANARY:
        return lines
    text = path.read_text(encoding="utf-8").splitlines(keepends=True)
    begin = text.index(BASE_BEGIN) + 1
    end = text.index(BASE_END) + 1
    return [(number, line) for number, line in lines if not begin <= number <= end]


def significant_lines(path: Path) -> list[tuple[int, str]]:
    """Numbered non-comment lines.

    Comment prose explains why a construct is forbidden and would otherwise
    match a search for that construct's own name.
    """
    return [
        (number, line)
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        )
        if not line.lstrip().startswith("#")
    ]


class InlinePinTests(unittest.TestCase):
    def test_inline_pytest_pins_match_the_lock(self) -> None:
        lock = json.loads(LOCK.read_text(encoding="utf-8"))
        inline = re.compile(r"pytest==([0-9][^\s\"']*)")
        found: list[tuple[str, int, str]] = []
        for path in workflow_sources():
            for number, line in significant_lines(path):
                match = inline.search(line)
                if match:
                    found.append((path.name, number, match.group(1)))

        # No Core workflow carries an inline pytest literal since the v1
        # kernels were retired (AGENTS.md §15); the lock's `pytest` key is
        # bound by tests/actions/test_install_consumer_ci.py. Any literal that
        # reappears here must still be a copy of the lock.
        for name, number, version in found:
            with self.subTest(workflow=name, line=number):
                self.assertEqual(
                    lock["pytest"],
                    version,
                    f"{name}:{number} pins pytest=={version} but the lock says "
                    f"{lock['pytest']}; bump the lock and follow it here",
                )


class LockBindingTests(unittest.TestCase):
    """Every Core-selected tool literal in a workflow is a copy of a lock key.

    ``toolchain-lock.json`` is the single organization toolchain-version
    authority. Workflow YAML cannot read JSON at parse time, so the literals
    stay where GitHub needs them; these tests make each one a bound copy, so a
    bump that edits the lock but misses a site — or edits a site but not the
    lock — fails here instead of drifting. They scan every workflow rather
    than naming sites, so a new copy is bound the moment it is written.
    """

    SEMGREP_LOCKS = ROOT / ".github" / "actions" / "install-semgrep" / "locks"
    BIOME_LOCKS = ROOT / ".github" / "actions" / "install-biome" / "locks"
    SDK_RUNTIME_LOCKS = ROOT / ".github" / "actions" / "provision-sdk" / "locks"

    #: Keys Core actually installs, selects, or stamps. `node` is deliberately
    #: absent: Core runs no Node program (AGENTS.md §26, `not_owned` in
    #: tool-ownership.json). `uv` is installed by install-consumer-ci and
    #: pinned in consumers by the stamped uv.toml.
    EXPECTED_KEYS = {
        "actionlint",
        "bandit",
        "biome",
        "gitleaks",
        "mypy",
        "pip",
        "pip-audit",
        "pre-commit",
        "pytest",
        "python",
        "ruff",
        "semgrep",
        "uv",
    }

    def setUp(self) -> None:
        self.lock = json.loads(LOCK.read_text(encoding="utf-8"))

    def _literals(self, pattern: re.Pattern[str]) -> list[tuple[str, int, str]]:
        return [
            (path.name, number, match.group(1))
            for path in workflow_sources()
            for number, line in head_lines(path)
            for match in pattern.finditer(line)
        ]

    def _assert_bound(
        self, key: str, found: list[tuple[str, int, str]], minimum: int
    ) -> None:
        self.assertGreaterEqual(
            len(found),
            minimum,
            f"expected at least {minimum} {key} literal(s) to bind; the scan "
            "pattern no longer matches the workflows",
        )
        for name, number, version in found:
            with self.subTest(tool=key, workflow=name, line=number):
                self.assertEqual(
                    self.lock[key],
                    version,
                    f"{name}:{number} selects {key} {version} but the lock "
                    f"says {self.lock[key]}; bump the lock and follow it here",
                )

    def test_lock_is_flat_and_carries_every_core_selected_tool(self) -> None:
        self.assertEqual(self.EXPECTED_KEYS, set(self.lock))
        for key, value in self.lock.items():
            with self.subTest(tool=key):
                self.assertIsInstance(value, str)
                self.assertRegex(value, r"^[0-9]+\.[0-9]+\.[0-9]+$")

    def test_semgrep_input_defaults_match_the_lock(self) -> None:
        # Input defaults (`default: "x.y.z"` under `semgrep-version:`) are
        # bound through YAML so the line need not mention semgrep.
        found: list[tuple[str, int, str]] = []
        for path in workflow_sources():
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            triggers = document.get(True, document.get("on")) or {}
            if not isinstance(triggers, dict):
                continue
            for trigger, spec in sorted(triggers.items(), key=str):
                inputs = (
                    (spec or {}).get("inputs", {}) if isinstance(spec, dict) else {}
                )
                default = (inputs.get("semgrep-version") or {}).get("default")
                if default is not None:
                    found.append((path.name, 0, f"{default}"))
        self._assert_bound("semgrep", found, minimum=3)

    def test_semgrep_inline_literals_match_the_lock(self) -> None:
        pattern = re.compile(
            r"(?i)semgrep[-_]version[^\n]*?[\"']([0-9]+\.[0-9]+\.[0-9]+)[\"']"
        )
        self._assert_bound("semgrep", self._literals(pattern), minimum=2)

    def test_semgrep_lock_version_has_a_hash_locked_install_contract(self) -> None:
        lock = self.SEMGREP_LOCKS / f"semgrep-{self.lock['semgrep']}.txt"
        self.assertTrue(lock.is_file(), f"missing {lock.relative_to(ROOT)}")

    def test_exact_python_versions_match_the_lock(self) -> None:
        # Only exact x.y.z selections are Core's interpreter pin; a bare
        # "3.12" is a reusable-workflow input default, not a lock copy.
        pattern = re.compile(r"python-version:\s*[\"']?([0-9]+\.[0-9]+\.[0-9]+)\b")
        self._assert_bound("python", self._literals(pattern), minimum=3)

    def test_python_lock_matches_the_sdk_runtime_closure(self) -> None:
        closure = self.SDK_RUNTIME_LOCKS / (
            f"cpython-{self.lock['python']}-linux-x86_64.txt"
        )
        self.assertTrue(
            closure.is_file(),
            f"no SDK runtime closure for the locked interpreter: {closure.name}",
        )

    def test_pre_commit_selection_matches_the_lock(self) -> None:
        # The v1 pre-commit kernel is retired (AGENTS.md §15); the lock key
        # remains the authority for any inline pre-commit literal a workflow
        # still carries.
        inline = re.compile(r"pre-commit==([0-9][^\s\"'$]*)")
        for name, number, version in self._literals(inline):
            with self.subTest(workflow=name, line=number):
                self.assertEqual(self.lock["pre-commit"], version)

    def test_pip_bootstrap_literals_match_the_lock(self) -> None:
        pattern = re.compile(r"pip==([0-9][^\s\"']*)")
        self._assert_bound("pip", self._literals(pattern), minimum=1)

    def test_gitleaks_selection_matches_the_lock(self) -> None:
        pattern = re.compile(r"GITLEAKS_VERSION=[\"']?([0-9]+\.[0-9]+\.[0-9]+)")
        self._assert_bound("gitleaks", self._literals(pattern), minimum=1)

    def test_actionlint_selection_matches_the_lock(self) -> None:
        pattern = re.compile(r"ACTIONLINT_VERSION=[\"']?([0-9]+\.[0-9]+\.[0-9]+)")
        self._assert_bound("actionlint", self._literals(pattern), minimum=1)

    def test_bandit_and_pip_audit_selections_match_the_lock(self) -> None:
        for key in ("bandit", "pip-audit"):
            pattern = re.compile(re.escape(key) + r"==([0-9][^\s\"']*)")
            self._assert_bound(key, self._literals(pattern), minimum=1)

    def test_security_workflow_installs_are_binary_only(self) -> None:
        """An sdist runs its setup at install time. The locked security
        tools are published as wheels, so the install refuses source."""
        text = (WORKFLOWS / "security.yml").read_text(encoding="utf-8")
        installs = [
            line
            for line in text.splitlines()
            if "pip install" in line and not line.lstrip().startswith("#")
        ]
        self.assertGreaterEqual(len(installs), 3)
        for line in installs:
            self.assertIn("--only-binary :all:", line, line)

    def test_setup_uv_selections_match_the_lock(self) -> None:
        # A consumer's stamped uv.toml carries `required-version = "==<lock>"`,
        # so a workflow that installs uv for a consumer's make-v1 phases (the
        # release runner's build) must install exactly the lock's uv. One at
        # 0.11.32 against a 0.13.8 lock failed a release build in repo-setup.
        # An omitted `version` floats to setup-uv's default and is refused too.
        found: list[tuple[str, int, str]] = []
        for path in workflow_sources():
            document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            for job_name, job in sorted((document.get("jobs") or {}).items()):
                for index, step in enumerate((job or {}).get("steps") or []):
                    uses = str((step or {}).get("uses", ""))
                    if not uses.startswith("astral-sh/setup-uv@"):
                        continue
                    version = ((step or {}).get("with") or {}).get("version")
                    with self.subTest(workflow=path.name, job=job_name, step=index):
                        self.assertIsNotNone(
                            version,
                            f"{path.name} job {job_name} step {index} installs uv "
                            "without an explicit `version`; select the lock's uv",
                        )
                    found.append((f"{path.name}:{job_name}", index, f"{version}"))
        self._assert_bound("uv", found, minimum=1)

    def test_biome_lock_version_has_a_verified_binary_contract(self) -> None:
        lock = self.BIOME_LOCKS / f"biome-{self.lock['biome']}.json"
        self.assertTrue(lock.is_file(), f"missing {lock.relative_to(ROOT)}")


class SemgrepInstallPathTests(unittest.TestCase):
    def test_no_workflow_installs_semgrep_with_raw_pip(self) -> None:
        pattern = re.compile(r"pip\s+install[^\n]*semgrep\s*==")
        offenders = [
            f"{path.name}:{number}: {line.strip()}"
            for path in workflow_sources()
            for number, line in significant_lines(path)
            if pattern.search(line)
        ]
        self.assertEqual(
            [],
            offenders,
            "install Semgrep through the hash-locked action; a bare "
            "`pip install semgrep==X` re-resolves the closure per run",
        )

    def test_every_semgrep_installing_workflow_uses_the_locked_action(self) -> None:
        referencing = {
            path.name
            for path in workflow_sources()
            if re.search(
                r"uses:\s*(?:\$/|Quantum-L9/l9-ci-core/)\.github/actions/install-semgrep",
                path.read_text(encoding="utf-8"),
            )
        }
        self.assertIn("central-semgrep.yml", referencing)
        self.assertNotIn(
            "org-ci.yml",
            referencing,
            "Semgrep runs nightly (docs/semgrep-runs-nightly.md)",
        )
        self.assertIn("analyze-semgrep.yml", referencing)
        for name in sorted(referencing):
            with self.subTest(workflow=name):
                text = (WORKFLOWS / name).read_text(encoding="utf-8")
                self.assertIn(
                    LOCKED_SEMGREP_ACTION,
                    text,
                    f"{name} must run Core's install-semgrep by `$/`, the "
                    "commit that also supplies invoke-sdk (§58)",
                )
                self.assertNotRegex(
                    text,
                    r"install-semgrep@v\d",
                    f"{name}: install-semgrep is a first-commit pin, not a "
                    "moving-major reference",
                )


class ProviderProvenanceTests(unittest.TestCase):
    def test_live_sdk_runs_receive_the_verified_semgrep_executable(self) -> None:
        for name in ("analyze-semgrep.yml", "central-semgrep.yml"):
            with self.subTest(workflow=name):
                text = (WORKFLOWS / name).read_text(encoding="utf-8")
                run_start = text.index("operation: semgrep-run")
                run_end = text.find("\n      - ", run_start)
                block = text[run_start : run_end if run_end != -1 else None]
                self.assertIn(
                    "provider-executable: ${{ steps.semgrep.outputs.executable }}",
                    block,
                    "semgrep-run must receive Core's verified executable rather "
                    "than resolve another installation from PATH",
                )


class GateResolutionTests(unittest.TestCase):
    """The resolution contract must not be revertible in silence.

    Restoring the ``repo-check`` leaf to a bare ``ruff check .`` is valid Make
    and passes every structural check, so without this nothing would notice
    the guarantee disappearing. The same applies to the CI lint job, which is
    the step that actually gates a merge.
    """

    REPO_MK = ROOT / "Repo.mk"
    SELF_CI = WORKFLOWS / "self-ci.yml"
    PREFLIGHT = "$(PYTHON) tools/check_toolchain_versions.py"

    def check_recipe(self) -> list[str]:
        text = self.REPO_MK.read_text(encoding="utf-8")
        match = re.search(r"(?m)^repo-check:.*\n((?:\t.*\n)+)", text)
        self.assertIsNotNone(match, "Repo.mk must implement repo-check")
        assert match is not None
        return [line.strip().lstrip("@") for line in match.group(1).splitlines()]

    def test_check_runs_the_preflight_first(self) -> None:
        self.assertEqual(
            self.PREFLIGHT,
            self.check_recipe()[0],
            "the toolchain preflight must run before any gate it protects",
        )

    def test_every_check_command_resolves_through_the_interpreter(self) -> None:
        for command in self.check_recipe():
            with self.subTest(command=command):
                self.assertTrue(
                    command.startswith("$(PYTHON) "),
                    "a bare executable lets PATH decide which code the gate "
                    "runs; resolve through the interpreter instead",
                )

    def test_ci_lint_job_does_not_invoke_bare_tools(self) -> None:
        bare = re.compile(r"^\s*run:\s*(ruff|mypy)\b")
        offenders = [
            f"self-ci.yml:{number}: {line.strip()}"
            for number, line in significant_lines(self.SELF_CI)
            if bare.search(line)
        ]
        self.assertEqual(
            [],
            offenders,
            "the lint job gates merges; a bare name there reintroduces the "
            "PATH ambiguity the check contract removes",
        )

    def test_ci_lint_job_runs_the_preflight(self) -> None:
        self.assertIn(
            "python tools/check_toolchain_versions.py",
            self.SELF_CI.read_text(encoding="utf-8"),
            "the merge-gating lint job must assert its toolchain too",
        )


if __name__ == "__main__":
    unittest.main()

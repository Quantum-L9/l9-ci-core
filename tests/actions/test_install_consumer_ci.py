"""Identity tests for the consumer CI installer action.

Pin strings must stay identical to Core's declared lock. Do not invent versions.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ACTION = ROOT / ".github" / "actions" / "install-consumer-ci"
PINS = ACTION / "requirements-consumer-ci.txt"
LOCK = ACTION / "toolchain-lock.json"
TOOLS = ACTION / "core-owned-tools.json"
INSTALL = ACTION / "install.sh"
ACTION_YML = ACTION / "action.yml"
PRECOMMIT = ROOT / ".pre-commit-config.yaml"
BIOME = ROOT / "presets" / "typescript" / "biome.json"
ROOT_INCLUDE = ROOT / "requirements-consumer-ci.txt"
REPO_RUNTIME = ROOT / "requirements-repo-runtime.txt"

PIN_RE = re.compile(r"^(ruff|mypy|pytest)==([0-9][^\s]+)$", re.M)
# Every Python package a consumer installs from Core instead of declaring it.
INSTALLER_TOOLS = (
    "pip",
    "pre-commit",
    "ruff",
    "mypy",
    "pytest",
    "pytest-xdist",
    "uv",
)
INSTALLER_RE = re.compile(
    r"^(pip|pre-commit|ruff|mypy|pytest-xdist|pytest|uv)==([0-9][^\s]+)$", re.M
)


def _pins() -> dict[str, str]:
    text = PINS.read_text(encoding="utf-8")
    found = dict(INSTALLER_RE.findall(text))
    if set(found) != set(INSTALLER_TOOLS):
        raise AssertionError(f"pin file missing exact toolchain lines: {found}")
    return found


class InstallConsumerCiTests(unittest.TestCase):
    def test_pin_file_and_lock_json_match(self) -> None:
        pins = _pins()
        lock = json.loads(LOCK.read_text(encoding="utf-8"))
        for tool in INSTALLER_TOOLS:
            with self.subTest(tool=tool):
                self.assertEqual(lock[tool], pins[tool])

    def test_pin_file_holds_only_exact_installer_lines(self) -> None:
        """A consumer declares none of these, so the installer is its only
        source: every line is an exact pin of a Core-owned pip tool."""
        lines = [
            line.strip()
            for line in PINS.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(len(INSTALLER_TOOLS), len(lines), lines)
        for line in lines:
            self.assertRegex(line, INSTALLER_RE)

    #: Core-owned PyPI tools the installer's pin file deliberately omits, and
    #: the one place each is installed instead (AGENTS.md §26).
    NOT_INSTALLER_TOOLS = {
        # the same action installs it on request from install-semgrep's
        # hash-locked closure
        "semgrep": "install-semgrep",
        # Core's security workflow installs both at the lock version
        "bandit": ".github/workflows/security.yml",
        "pip-audit": ".github/workflows/security.yml",
    }

    def test_installer_covers_every_core_owned_pip_tool_but_the_declared_few(
        self,
    ) -> None:
        """Every Core-owned tool a consumer could take from PyPI is installable
        from the pin file, except the tools named in NOT_INSTALLER_TOOLS, each
        of which another Core surface installs at the lock version."""
        tools = json.loads(TOOLS.read_text(encoding="utf-8"))
        pip_tools = {t["name"] for t in tools["tools"] if "pip" in t["ecosystems"]}
        self.assertLessEqual(set(self.NOT_INSTALLER_TOOLS), pip_tools)
        self.assertEqual(
            pip_tools - set(self.NOT_INSTALLER_TOOLS), set(INSTALLER_TOOLS)
        )

    def test_repo_runtime_pins_match_the_lock(self) -> None:
        """Core's own gate toolchain must come from the same canonical owner.

        ``requirements-repo-runtime.txt`` provisions the interpreter that
        Core's ``Repo.mk`` ``repo-check`` leaf runs ruff and mypy through, and
        ``tools/check_toolchain_versions.py`` asserts that interpreter against
        ``toolchain-lock.json``. pytest is there because Core's own suite runs
        the pytest preset for real (AGENTS.md §67,
        ``tests/repo_execution/test_documentation_scope.py``). If this file could drift from the lock, the
        preflight would fail for a repository that had correctly installed
        what its own requirements declared — the pin files would disagree and
        the gate would blame the environment.

        Every other copy of these versions is already bound to the lock
        (installer pins, pre-commit rev, Biome schema). This closes the last
        one, so the lock is the single place a version is decided.
        """
        lock = json.loads(LOCK.read_text(encoding="utf-8"))
        runtime = dict(PIN_RE.findall(REPO_RUNTIME.read_text(encoding="utf-8")))
        self.assertEqual(
            {"ruff", "mypy", "pytest"},
            set(runtime),
            "requirements-repo-runtime.txt must pin exactly ruff, mypy and "
            "pytest; the gate imports ruff and mypy through `$(PYTHON) -m` and "
            "the preset witness runs pytest the same way",
        )
        for tool in ("ruff", "mypy", "pytest"):
            with self.subTest(tool=tool):
                self.assertEqual(
                    lock[tool],
                    runtime[tool],
                    f"{tool} differs between toolchain-lock.json and "
                    "requirements-repo-runtime.txt; bump the lock and let "
                    "every other pin follow it",
                )

    def test_biome_lock_matches_preset_schema(self) -> None:
        lock = json.loads(LOCK.read_text(encoding="utf-8"))
        schema = json.loads(BIOME.read_text(encoding="utf-8"))["$schema"]
        match = re.search(r"/schemas/([0-9.]+)/", schema)
        self.assertIsNotNone(match, f"biome schema unreadable: {schema}")
        self.assertEqual(lock["biome"], match.group(1))

    def test_precommit_rev_equals_ruff_pin(self) -> None:
        pins = _pins()
        text = PRECOMMIT.read_text(encoding="utf-8")
        match = re.search(r"(?m)^\s+rev:\s+(v[0-9.]+)\s*$", text)
        self.assertIsNotNone(match, "pre-commit ruff rev missing")
        self.assertEqual(match.group(1), f"v{pins['ruff']}")

    def test_root_file_is_include_only(self) -> None:
        text = ROOT_INCLUDE.read_text(encoding="utf-8")
        self.assertIn(
            "-r .github/actions/install-consumer-ci/requirements-consumer-ci.txt",
            text,
        )
        self.assertIsNone(PIN_RE.search(text))

    def test_core_owned_tools_are_exactly_the_lock_dependencies(self) -> None:
        """``core-owned-tools.json`` is the version-free list a Dependabot
        renderer ignores (lane 3). It must name every lock key that a consumer
        can declare as a dependency, and nothing the lock does not own.
        """
        lock = json.loads(LOCK.read_text(encoding="utf-8"))
        tools = json.loads(TOOLS.read_text(encoding="utf-8"))
        self.assertEqual("l9.core-owned-tools/v1", tools["schema"])
        self.assertEqual(
            ".github/actions/install-consumer-ci/toolchain-lock.json", tools["lock"]
        )
        excluded = set(tools["non_dependency_lock_keys"])
        self.assertEqual({"grype", "python"}, excluded)
        self.assertLessEqual(excluded, set(lock))
        names = [tool["name"] for tool in tools["tools"]]
        self.assertEqual(sorted(names), names, "keep tools sorted by name")
        self.assertEqual(set(lock) - excluded, set(names))

    def test_core_owned_tools_carry_identifiers_and_no_versions(self) -> None:
        tools = json.loads(TOOLS.read_text(encoding="utf-8"))
        ecosystems = {"npm", "pip", "pre-commit", "uv"}
        for tool in tools["tools"]:
            with self.subTest(tool=tool["name"]):
                self.assertEqual({"ecosystems", "name"}, set(tool))
                self.assertTrue(tool["ecosystems"])
                self.assertLessEqual(set(tool["ecosystems"]), ecosystems)
                for identifiers in tool["ecosystems"].values():
                    self.assertTrue(identifiers)
                    for identifier in identifiers:
                        self.assertNotRegex(identifier, r"[=<>~^]|@\d")
        self.assertNotRegex(TOOLS.read_text(encoding="utf-8"), r"\d+\.\d+\.\d+")

    def test_install_sh_rejects_unpinned_ruff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            (dest / "install.sh").write_text(
                INSTALL.read_text(encoding="utf-8"), encoding="utf-8"
            )
            (dest / "requirements-consumer-ci.txt").write_text(
                "pip==26.2.1\npre-commit==4.4.0\nruff\nmypy==2.3.0\npytest==9.1.1\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                ["bash", str(dest / "install.sh")],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("unpinned", proc.stderr)

    def test_install_sh_requires_every_installer_pin(self) -> None:
        """A consumer declares no Core tool, so a pin file that drops one would
        silently leave the consumer without it. The installer refuses."""
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            (dest / "install.sh").write_text(
                INSTALL.read_text(encoding="utf-8"), encoding="utf-8"
            )
            (dest / "requirements-consumer-ci.txt").write_text(
                "pip==26.2.1\nruff==0.16.1\nmypy==2.3.0\npytest==9.1.1\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                ["bash", str(dest / "install.sh")],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("missing pre-commit== pin", proc.stderr)


class RemotePinFetchTests(unittest.TestCase):
    def test_remote_pin_fetch_refuses_any_protocol_but_https(self) -> None:
        """SonarCloud shell:S6506: without a co-located pin file the installer
        fetches it with ``-L``; every hop is restricted to HTTPS at TLS 1.2+.
        The fetched file is then validated exactly as a local one."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            action = root / "install-consumer-ci"
            action.mkdir()
            (action / "install.sh").write_text(
                INSTALL.read_text(encoding="utf-8"), encoding="utf-8"
            )
            bin_dir = root / "bin"
            bin_dir.mkdir()
            trace = root / "curl-trace"
            (bin_dir / "curl").write_text(
                "#!/usr/bin/env bash\n"
                f'echo "$@" >> "{trace}"\n'
                'out=""\n'
                "while [[ $# -gt 0 ]]; do\n"
                '  if [[ "$1" == "-o" ]]; then out="$2"; shift; fi\n'
                "  shift\n"
                "done\n"
                'printf "ruff\\n" > "$out"\n',
                encoding="utf-8",
            )
            (bin_dir / "curl").chmod(0o755)
            proc = subprocess.run(
                ["bash", str(action / "install.sh")],
                check=False,
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    "L9_CI_CORE_REF": "v2",
                },
            )
            # The fetched (unpinned) file is refused by the same validation.
            self.assertEqual(2, proc.returncode, proc.stderr)
            self.assertIn("unpinned", proc.stderr)
            (invocation,) = trace.read_text(encoding="utf-8").splitlines()
            self.assertTrue(invocation.startswith("-fsSL --proto =https --tlsv1.2 "))
            self.assertIn(
                "https://raw.githubusercontent.com/Quantum-L9/l9-ci-core/v2/"
                ".github/actions/install-consumer-ci/requirements-consumer-ci.txt",
                invocation,
            )


def _stage_installer(
    tmp: Path, semgrep_version: str
) -> tuple[Path, Path, dict[str, str]]:
    """A copy of this action beside a fake install-semgrep, with ``python -m pip``
    stubbed out, so the semgrep hand-off runs without installing anything."""
    action = tmp / "install-consumer-ci"
    action.mkdir()
    (action / "install.sh").write_text(
        INSTALL.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (action / "requirements-consumer-ci.txt").write_text(
        PINS.read_text(encoding="utf-8"), encoding="utf-8"
    )
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    lock["semgrep"] = semgrep_version
    (action / "toolchain-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    semgrep = tmp / "install-semgrep"
    semgrep.mkdir()
    record = tmp / "semgrep-version-requested"
    (semgrep / "install.sh").write_text(
        f'#!/usr/bin/env bash\nprintf %s "$L9_SEMGREP_VERSION" > {record}\n',
        encoding="utf-8",
    )
    shim = tmp / "bin"
    shim.mkdir()
    real = subprocess.run(
        ["bash", "-c", "command -v python3"], capture_output=True, text=True, check=True
    ).stdout.strip()
    (shim / "python").write_text(
        f'#!/usr/bin/env bash\nif [[ "$1" == "-m" && "$2" == "pip" ]]; then exit 0; fi\nexec {real} "$@"\n',
        encoding="utf-8",
    )
    (shim / "python").chmod(0o755)
    env = {"PATH": f"{shim}:/usr/bin:/bin"}
    return action, record, env


class SemgrepOptionTests(unittest.TestCase):
    def test_action_semgrep_input_defaults_on_and_names_no_version(self) -> None:
        action = yaml.safe_load(ACTION_YML.read_text(encoding="utf-8"))
        self.assertEqual({"semgrep"}, set(action["inputs"]))
        self.assertEqual("true", action["inputs"]["semgrep"]["default"])
        step = action["runs"]["steps"][0]
        self.assertEqual("install", step["id"])
        self.assertEqual("${{ inputs.semgrep }}", step["env"]["L9_INSTALL_SEMGREP"])
        self.assertEqual(
            "${{ steps.install.outputs.executable }}",
            action["outputs"]["semgrep-executable"]["value"],
        )

    def test_semgrep_true_installs_the_locked_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            action, record, env = _stage_installer(Path(tmp), "9.8.7")
            proc = subprocess.run(
                ["bash", str(action / "install.sh")],
                env={**env, "L9_INSTALL_SEMGREP": "true"},
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertEqual("9.8.7", record.read_text(encoding="utf-8"))

    def test_semgrep_on_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            action, record, env = _stage_installer(Path(tmp), "9.8.7")
            proc = subprocess.run(
                ["bash", str(action / "install.sh")],
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertEqual("9.8.7", record.read_text(encoding="utf-8"))

    def test_semgrep_false_skips_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            action, record, env = _stage_installer(Path(tmp), "9.8.7")
            proc = subprocess.run(
                ["bash", str(action / "install.sh")],
                env={**env, "L9_INSTALL_SEMGREP": "false"},
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertFalse(record.exists())

    def test_semgrep_rejects_anything_but_true_or_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            action, record, env = _stage_installer(Path(tmp), "9.8.7")
            proc = subprocess.run(
                ["bash", str(action / "install.sh")],
                env={**env, "L9_INSTALL_SEMGREP": "1.171.0"},
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(2, proc.returncode, proc.stderr)
            self.assertIn('must be "true" or "false"', proc.stderr)
            self.assertFalse(record.exists())


if __name__ == "__main__":
    unittest.main()

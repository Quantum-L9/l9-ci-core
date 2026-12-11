"""Hash-locked Semgrep installer (``.github/actions/install-semgrep``).

The central required workflow selects an exact Semgrep version, but an exact
``semgrep==X`` still let pip resolve the rest of the closure against a moving
runner image. The installer therefore refuses any version without a lock file
that names every package, version, and wheel digest, and installs only from it.
These tests keep the lock honest for the version Core selects by default and
keep the installer fail-closed without ever running pip.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
ACTION = ROOT / ".github" / "actions" / "install-semgrep"
INSTALL = ACTION / "install.sh"
LOCKS = ACTION / "locks"
GENERATOR = ACTION / "lock_semgrep.py"
ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"


def load_generator():
    spec = importlib.util.spec_from_file_location("lock_semgrep", GENERATOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


REQUIREMENT = re.compile(r"^([a-z0-9][a-z0-9-]*)==(\S+) \\$")
HASH = re.compile(r"^    --hash=sha256:[0-9a-f]{64}( \\)?$")


def central_semgrep_version() -> str:
    document = yaml.safe_load(ORG_CI.read_text(encoding="utf-8"))
    triggers = document[True] if True in document else document["on"]
    versions = {
        str(triggers[trigger]["inputs"]["semgrep-version"]["default"])
        for trigger in ("workflow_dispatch", "workflow_call")
    }
    assert len(versions) == 1, versions
    return versions.pop()


def parse_lock(path: Path) -> dict[str, tuple[str, int]]:
    """Return ``{project: (version, digest_count)}`` and reject malformed lines."""
    pins: dict[str, tuple[str, int]] = {}
    current: str | None = None
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line or line.startswith("#"):
            current = None
            continue
        requirement = REQUIREMENT.match(line)
        if requirement:
            current = requirement.group(1)
            if current in pins:
                raise AssertionError(f"{path.name}:{number}: duplicate {current}")
            pins[current] = (requirement.group(2), 0)
            continue
        if HASH.match(line) and current is not None:
            version, count = pins[current]
            pins[current] = (version, count + 1)
            continue
        raise AssertionError(
            f"{path.name}:{number}: unlocked or malformed line: {line!r}"
        )
    return pins


class LockContractTests(unittest.TestCase):
    def test_default_central_version_has_a_lock(self) -> None:
        version = central_semgrep_version()
        lock = LOCKS / f"semgrep-{version}.txt"
        self.assertTrue(lock.is_file(), f"missing lock for central default: {lock}")
        pins = parse_lock(lock)
        self.assertEqual(version, pins["semgrep"][0])

    def test_every_lock_pins_exact_versions_with_digests(self) -> None:
        locks = sorted(LOCKS.glob("semgrep-*.txt"))
        self.assertTrue(locks, "no lock files shipped with the action")
        for lock in locks:
            with self.subTest(lock=lock.name):
                version = lock.name[len("semgrep-") : -len(".txt")]
                self.assertRegex(version, r"^[0-9]+\.[0-9]+\.[0-9]+$")
                pins = parse_lock(lock)
                self.assertEqual(version, pins["semgrep"][0])
                self.assertIn("pip", pins, "pip itself must be part of the lock")
                for project, (pinned, digests) in pins.items():
                    self.assertRegex(pinned, r"^[0-9A-Za-z.!+-]+$", project)
                    self.assertGreaterEqual(digests, 1, f"{project} has no digest")


class GeneratorTests(unittest.TestCase):
    """The lock's "regenerate with that script" promise has a real script."""

    def setUp(self) -> None:
        self.module = load_generator()

    def test_every_lock_names_the_shipped_generator(self) -> None:
        self.assertTrue(GENERATOR.is_file())
        for lock in sorted(LOCKS.glob("semgrep-*.txt")):
            with self.subTest(lock=lock.name):
                header = lock.read_text(encoding="utf-8").split("\n\n", 1)[0]
                self.assertIn("lock_semgrep.py", header)

    def test_rendered_lock_round_trips_through_the_installer_parser(self) -> None:
        text = self.module.render(
            "1.2.3",
            "3.12",
            [
                ("pip", "26.2.1", ["a" * 64]),
                ("semgrep", "1.2.3", ["b" * 64, "c" * 64]),
            ],
        )
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "semgrep-1.2.3.txt"
            lock.write_text(text, encoding="utf-8")
            pins = parse_lock(lock)
        self.assertEqual({"pip": ("26.2.1", 1), "semgrep": ("1.2.3", 2)}, pins)
        self.assertNotIn("sdist", text)

    def test_project_names_are_canonicalised(self) -> None:
        self.assertEqual("annotated-types", self.module.canonical("Annotated_Types"))
        self.assertEqual("ruamel-yaml", self.module.canonical("ruamel.yaml"))

    def test_generator_refuses_inexact_versions_before_any_network(self) -> None:
        for argv in (["--version", "1.171"], ["--version", "latest"]):
            with self.subTest(argv=argv):
                self.assertEqual(2, self.module.main(argv))
        self.assertEqual(2, self.module.main(["--version", "1.0.0", "--python", "312"]))

    def test_generator_platforms_match_the_central_runner_class(self) -> None:
        """org-ci.yml runs on manylinux x86_64; the lock must resolve for it."""
        self.assertTrue(all(p.endswith("x86_64") for p in self.module.PLATFORMS))
        self.assertIn("manylinux_2_34_x86_64", self.module.PLATFORMS)


class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        shutil.copy(INSTALL, self.tmp / "install.sh")
        (self.tmp / "locks").mkdir()
        # A pip shim that records any invocation: the refusal paths must exit
        # before pip is ever reached, and this proves it rather than assumes it.
        shim = self.tmp / "bin"
        shim.mkdir()
        (shim / "python").write_text(
            "#!/usr/bin/env bash\n"
            'echo "$@" >> "$PIP_TRACE"\n'
            'if [[ "$1" == "-c" ]]; then printf "%s\\n" "$LOCKED_SCRIPTS"; fi\n',
            encoding="utf-8",
        )
        (shim / "python").chmod(0o755)
        self.trace = self.tmp / "pip-trace"
        self.locked_scripts = self.tmp / "locked-scripts"
        self.locked_scripts.mkdir()

    def run_installer(
        self, version: str, *, output: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        import os

        env = dict(os.environ)
        env["L9_SEMGREP_VERSION"] = version
        env["PATH"] = f"{self.tmp / 'bin'}:{env['PATH']}"
        env["PIP_TRACE"] = str(self.trace)
        env["LOCKED_SCRIPTS"] = str(self.locked_scripts)
        if output is not None:
            env["GITHUB_OUTPUT"] = str(output)
        return subprocess.run(
            ["bash", str(self.tmp / "install.sh")],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )

    def test_unlocked_version_is_refused_before_pip(self) -> None:
        proc = self.run_installer("9.9.9")
        self.assertEqual(2, proc.returncode, proc.stderr)
        self.assertIn("no locked install contract for semgrep 9.9.9", proc.stderr)
        self.assertFalse(self.trace.exists(), "pip ran for an unlocked version")

    def test_inexact_version_is_refused_before_pip(self) -> None:
        for version in ("", "1.171", "latest", "1.171.0;rm"):
            with self.subTest(version=version):
                proc = self.run_installer(version)
                self.assertEqual(2, proc.returncode, proc.stderr)
                self.assertIn("exact x.y.z", proc.stderr)
        self.assertFalse(self.trace.exists())

    def test_lock_that_does_not_pin_the_requested_semgrep_is_refused(self) -> None:
        (self.tmp / "locks" / "semgrep-1.0.0.txt").write_text(
            "requests==2.0.0 \\\n    --hash=sha256:" + "0" * 64 + "\n",
            encoding="utf-8",
        )
        proc = self.run_installer("1.0.0")
        self.assertEqual(2, proc.returncode, proc.stderr)
        self.assertIn("does not pin semgrep==1.0.0", proc.stderr)
        self.assertFalse(self.trace.exists())

    def test_installer_requires_hashes_and_wheels_only(self) -> None:
        text = INSTALL.read_text(encoding="utf-8")
        self.assertIn("--require-hashes", text)
        self.assertIn("--only-binary :all:", text)
        self.assertNotRegex(text, r"pip install[^\n]*--upgrade")

    def test_success_emits_verified_provider_and_lock_provenance(self) -> None:
        version = "1.0.0"
        lock = self.tmp / "locks" / f"semgrep-{version}.txt"
        lock.write_text(
            f"semgrep=={version} \\\n    --hash=sha256:" + "0" * 64 + "\n",
            encoding="utf-8",
        )
        semgrep = self.locked_scripts / "semgrep"
        semgrep.write_text(f"#!/usr/bin/env bash\necho {version}\n", encoding="utf-8")
        semgrep.chmod(0o755)
        path_semgrep = self.tmp / "bin" / "semgrep"
        path_semgrep.write_text("#!/usr/bin/env bash\necho 9.9.9\n", encoding="utf-8")
        path_semgrep.chmod(0o755)
        output = self.tmp / "github-output"

        proc = self.run_installer(version, output=output)

        self.assertEqual(0, proc.returncode, proc.stderr)
        values = dict(
            line.split("=", 1)
            for line in output.read_text(encoding="utf-8").splitlines()
        )
        self.assertEqual(str(semgrep), values["executable"])
        self.assertEqual(version, values["provider-version"])
        self.assertEqual(f"locks/semgrep-{version}.txt", values["lock-file"])
        self.assertRegex(values["lock-sha256"], r"^[0-9a-f]{64}$")
        self.assertIn("sysconfig.get_path", self.trace.read_text(encoding="utf-8"))

    def test_action_declares_the_version_input_and_runs_the_installer(self) -> None:
        action = yaml.safe_load((ACTION / "action.yml").read_text(encoding="utf-8"))
        self.assertTrue(action["inputs"]["semgrep-version"]["required"])
        self.assertEqual("composite", action["runs"]["using"])
        self.assertEqual(
            "${{ steps.install.outputs.executable }}",
            action["outputs"]["executable"]["value"],
        )
        self.assertEqual(
            "${{ steps.install.outputs.lock-sha256 }}",
            action["outputs"]["lock-sha256"]["value"],
        )
        steps = action["runs"]["steps"]
        self.assertEqual(1, len(steps))
        self.assertEqual("install", steps[0]["id"])
        self.assertIn("install.sh", steps[0]["run"])
        self.assertEqual(
            "${{ inputs.semgrep-version }}", steps[0]["env"]["L9_SEMGREP_VERSION"]
        )


# --- Closure verification and overrides ------------------------------------
# install.sh installs a lock with --no-deps so that a lock may declare an
# override (`# override: name==version`): a patched dependency release that
# Semgrep's own metadata does not allow yet (Semgrep pins mcp==1.29.0).
# verify_closure.py then proves the installed closure whole and consistent
# and accepts only declared overrides. No test here installs anything.

LINUX = {
    "implementation_name": "cpython",
    "implementation_version": "3.12.0",
    "os_name": "posix",
    "platform_machine": "x86_64",
    "platform_python_implementation": "CPython",
    "platform_release": "",
    "platform_system": "Linux",
    "platform_version": "",
    "python_full_version": "3.12.0",
    "python_version": "3.12",
    "sys_platform": "linux",
}


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ACTION / filename)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verify = load("install_semgrep_verify_closure_test", "verify_closure.py")


def closure():
    """A small closure shaped like Semgrep's: an exact pin, an extra, a marker."""
    pins = {
        "semgrep": "1.0.0",
        "mcp": "1.30.0",
        "pyjwt": "2.15.1",
        "cryptography": "51.0.1",
        "anyio": "4.16.0",
    }
    dists = {
        "semgrep": (
            "1.0.0",
            [
                "mcp==1.29.0",
                "pyjwt[crypto]<3,>=2.15.0",
                'pywin32==311; sys_platform == "win32"',
            ],
        ),
        "mcp": ("1.30.0", ["anyio>=4.5", 'typer>=0.16.0; extra == "cli"']),
        "pyjwt": ("2.15.1", ['cryptography>=3.4.0; extra == "crypto"']),
        "cryptography": ("51.0.1", []),
        "anyio": ("4.16.0", []),
    }
    return pins, dists


class CheckTests(unittest.TestCase):
    def test_declared_override_is_the_only_accepted_conflict(self) -> None:
        pins, dists = closure()
        self.assertEqual([], verify.check(pins, {"mcp": "1.30.0"}, dists, LINUX))

    def test_an_undeclared_conflict_fails(self) -> None:
        pins, dists = closure()
        errors = verify.check(pins, {}, dists, LINUX)
        self.assertEqual(1, len(errors), errors)
        self.assertIn("semgrep requires mcp==1.29.0", errors[0])
        self.assertIn("the lock pins mcp==1.30.0", errors[0])

    def test_a_stale_override_fails(self) -> None:
        pins, dists = closure()
        pins["mcp"] = "1.29.0"
        dists["mcp"] = ("1.29.0", dists["mcp"][1])
        errors = verify.check(pins, {"mcp": "1.29.0"}, dists, LINUX)
        self.assertEqual(1, len(errors), errors)
        self.assertIn("override mcp==1.29.0 is stale", errors[0])

    def test_an_override_must_be_the_locked_version(self) -> None:
        pins, dists = closure()
        errors = verify.check(pins, {"mcp": "1.31.0"}, dists, LINUX)
        self.assertTrue(
            any("override mcp==1.31.0 is not the version" in e for e in errors), errors
        )

    def test_a_dependency_the_lock_does_not_name_fails(self) -> None:
        pins, dists = closure()
        del pins["anyio"]
        del dists["anyio"]
        errors = verify.check(pins, {"mcp": "1.30.0"}, dists, LINUX)
        self.assertEqual(
            ["mcp requires anyio>=4.5, which the lock does not pin"], errors
        )

    def test_extras_a_locked_package_asks_for_are_checked(self) -> None:
        pins, dists = closure()
        del pins["cryptography"]
        del dists["cryptography"]
        errors = verify.check(pins, {"mcp": "1.30.0"}, dists, LINUX)
        self.assertEqual(1, len(errors), errors)
        self.assertIn("pyjwt[crypto] requires cryptography", errors[0])

    def test_markers_that_do_not_apply_are_ignored(self) -> None:
        # pywin32 (win32 only) and typer (mcp[cli], never requested) are absent.
        pins, dists = closure()
        self.assertNotIn("pywin32", pins)
        self.assertNotIn("typer", pins)
        self.assertEqual([], verify.check(pins, {"mcp": "1.30.0"}, dists, LINUX))

    def test_installed_versions_must_equal_the_lock(self) -> None:
        pins, dists = closure()
        dists["anyio"] = ("4.17.0", [])
        errors = verify.check(pins, {"mcp": "1.30.0"}, dists, LINUX)
        self.assertEqual(["anyio is installed at 4.17.0, the lock pins 4.16.0"], errors)

    def test_a_locked_package_that_is_not_installed_fails(self) -> None:
        pins, dists = closure()
        del dists["anyio"]
        errors = verify.check(pins, {"mcp": "1.30.0"}, dists, LINUX)
        self.assertEqual(["anyio==4.16.0 is locked but not installed"], errors)


class LockOverrideTests(unittest.TestCase):
    def test_rendered_overrides_round_trip_through_the_verifier_parser(self) -> None:
        text = load_generator().render(
            "1.2.3",
            "3.12",
            [("mcp", "1.30.0", ["a" * 64]), ("semgrep", "1.2.3", ["b" * 64])],
            {"mcp": "1.30.0"},
        )
        header = text.split("\n\n", 1)[0]
        self.assertIn("# override: mcp==1.30.0", header)
        self.assertIn("uv --override resolution", header)
        pins, overrides = verify.parse_lock(text)
        self.assertEqual({"mcp": "1.30.0", "semgrep": "1.2.3"}, pins)
        self.assertEqual({"mcp": "1.30.0"}, overrides)

    def test_a_lock_without_overrides_renders_as_before(self) -> None:
        text = load_generator().render(
            "1.2.3", "3.12", [("semgrep", "1.2.3", ["b" * 64])]
        )
        self.assertNotIn("override", text)
        self.assertIn("from a pip resolution of semgrep==1.2.3", text)

    def test_generator_refuses_malformed_or_semgrep_overrides(self) -> None:
        for argv in (
            ["--version", "1.0.0", "--override", "mcp>=1.30"],
            ["--version", "1.0.0", "--override", "semgrep==1.0.1"],
            [
                "--version",
                "1.0.0",
                "--override",
                "mcp==1.30.0",
                "--override",
                "MCP==1.30.1",
            ],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(2, load_generator().main(argv))

    def test_the_generator_checks_closures_for_the_central_runner_class(self) -> None:
        environment = load_generator().target_environment("3.12")
        self.assertEqual("linux", environment["sys_platform"])
        self.assertEqual("x86_64", environment["platform_machine"])
        self.assertEqual("3.12", environment["python_version"])

    def test_every_shipped_override_is_pinned_at_its_declared_version(self) -> None:
        for lock in sorted(LOCKS.glob("semgrep-*.txt")):
            with self.subTest(lock=lock.name):
                pins, overrides = verify.parse_lock(lock.read_text(encoding="utf-8"))
                self.assertIn("semgrep", pins)
                self.assertNotIn("semgrep", overrides)
                for name, version in overrides.items():
                    self.assertEqual(version, pins.get(name), name)


class InstallerWiringTests(unittest.TestCase):
    def test_installer_installs_without_resolution_then_verifies_the_closure(
        self,
    ) -> None:
        text = (ACTION / "install.sh").read_text(encoding="utf-8")
        install = next(
            line
            for line in text.splitlines()
            if line.startswith("python -m pip install")
        )
        for flag in ("--no-deps", "--require-hashes", "--only-binary :all:"):
            self.assertIn(flag, install)
        verify_line = 'python "${HERE}/verify_closure.py" "${VERSION}"'
        self.assertIn(verify_line, text)
        self.assertLess(text.index(install), text.index(verify_line))
        # Verification precedes resolving and trusting the console script.
        self.assertLess(text.index(verify_line), text.index("sysconfig.get_path"))


class VerifierCliTests(unittest.TestCase):
    def test_cli_takes_an_exact_version_never_a_path(self) -> None:
        for argv in (
            ["verify_closure.py"],
            ["verify_closure.py", "1.188"],
            ["verify_closure.py", "../../etc/passwd"],
            ["verify_closure.py", "1.0.0", "extra"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(2, verify.main(argv))

    def test_cli_refuses_a_version_without_a_shipped_lock(self) -> None:
        self.assertEqual(2, verify.main(["verify_closure.py", "9.9.9"]))

    def test_cli_reports_violations_and_success(self) -> None:
        with mock.patch.object(verify, "verify_text", return_value=["boom"]):
            self.assertEqual(1, verify.main(["verify_closure.py", "1.188.0"]))
        with mock.patch.object(verify, "verify_text", return_value=[]):
            self.assertEqual(0, verify.main(["verify_closure.py", "1.188.0"]))

    def test_a_lock_without_semgrep_is_refused(self) -> None:
        text = "pip==26.2.1 \\\n    --hash=sha256:" + "0" * 64 + "\n"
        self.assertEqual(["the lock pins no semgrep"], verify.verify_text(text))

    def test_verify_text_checks_the_inventory_it_is_given(self) -> None:
        pins, dists = closure()
        text = "# override: mcp==1.30.0\n" + "".join(
            f"{name}=={version} \\\n    --hash=sha256:{'0' * 64}\n"
            for name, version in pins.items()
        )
        self.assertEqual([], verify.verify_text(text, lambda names: dict(dists)))
        with mock.patch.object(verify, "installed", lambda names: {}):
            errors = verify.verify_text(text)
        self.assertIn("semgrep==1.0.0 is locked but not installed", errors)

    def test_installed_reads_this_interpreters_metadata(self) -> None:
        found = verify.installed(["pip", "l9-no-such-distribution"])
        self.assertEqual(["pip"], list(found))
        self.assertRegex(found["pip"][0], r"^\d+\.")


def fake_wheel(directory: Path, name: str, version: str, requires: list[str]) -> Path:
    """A wheel with only METADATA, enough for the generator's closure check."""
    wheel = directory / f"{name}-{version}-py3-none-any.whl"
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    metadata += "".join(f"Requires-Dist: {r}\n" for r in requires)
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(f"{name}-{version}.dist-info/METADATA", metadata)
    return wheel


class GeneratorOverrideTests(unittest.TestCase):
    """The override path of lock_semgrep.py, with uv, pip and PyPI faked."""

    def setUp(self) -> None:
        self.module = load_generator()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def uv_result(self, stdout: str, returncode: int = 0):
        return subprocess.CompletedProcess(["uv"], returncode, stdout, "uv said no")

    def resolve(self, stdout: str, *, returncode: int = 0, wheels: int | None = None):
        downloaded: list[list[str]] = []

        def download(requirements, python, destination, *, no_deps):
            downloaded.append(list(requirements))
            self.assertTrue(no_deps)
            for requirement in requirements[: wheels if wheels is not None else None]:
                name, version = requirement.split("==")
                fake_wheel(destination, name, version, [])

        with (
            mock.patch.object(self.module.shutil, "which", return_value="/opt/uv"),
            mock.patch.object(
                self.module.subprocess,
                "run",
                return_value=self.uv_result(stdout, returncode),
            ) as run,
            mock.patch.object(self.module, "pip_download", side_effect=download),
        ):
            wheels_found = self.module.resolve_overridden(
                "1.0.0", "3.12", {"mcp": "1.30.0"}, self.tmp
            )
        return wheels_found, run, downloaded

    def test_overrides_resolve_with_uv_then_download_each_pin_without_deps(
        self,
    ) -> None:
        wheels, run, downloaded = self.resolve("mcp==1.30.0\nsemgrep==1.0.0\n")
        self.assertEqual(2, len(wheels))
        self.assertEqual([["mcp==1.30.0", "semgrep==1.0.0"]], downloaded)
        argv = run.call_args.args[0]
        self.assertEqual("/opt/uv", argv[0])
        for flag in (
            "--override",
            "--no-config",
            "--only-binary",
            "x86_64-manylinux_2_34",
        ):
            self.assertIn(flag, argv)
        self.assertEqual("semgrep==1.0.0\n", run.call_args.kwargs["input"])
        overrides = (self.tmp / "overrides.txt").read_text(encoding="utf-8")
        self.assertEqual("mcp==1.30.0\n", overrides)

    def test_override_resolution_fails_closed(self) -> None:
        cases = (
            ("uv failure", "", 1, None),
            ("not a pin", "mcp>=1.30\n", 0, None),
            ("override dropped", "mcp==1.29.0\nsemgrep==1.0.0\n", 0, None),
            ("missing wheel", "mcp==1.30.0\nsemgrep==1.0.0\n", 0, 1),
        )
        for label, stdout, returncode, wheels in cases:
            with self.subTest(label), self.assertRaises(self.module.LockError):
                self.resolve(stdout, returncode=returncode, wheels=wheels)
            shutil.rmtree(self.tmp)
            self.tmp.mkdir()

    def test_overrides_need_uv_on_path(self) -> None:
        with (
            mock.patch.object(self.module.shutil, "which", return_value=None),
            self.assertRaises(self.module.LockError),
        ):
            self.module.resolve_overridden("1.0.0", "3.12", {"mcp": "1.30.0"}, self.tmp)

    def test_pip_download_targets_the_runner_class(self) -> None:
        ok = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(self.module.subprocess, "run", return_value=ok) as run:
            self.module.pip_download(["a==1"], "3.12", self.tmp, no_deps=True)
        argv = run.call_args.args[0]
        self.assertIn("--no-deps", argv)
        self.assertIn("cp312", argv)
        self.assertEqual(len(self.module.PLATFORMS), argv.count("--platform"))
        failed = subprocess.CompletedProcess([], 1, "", "no")
        with (
            mock.patch.object(self.module.subprocess, "run", return_value=failed),
            self.assertRaises(self.module.LockError),
        ):
            self.module.pip_download(["a==1"], "3.12", self.tmp, no_deps=False)

    def test_wheel_metadata_reads_version_and_requirements(self) -> None:
        wheel = fake_wheel(self.tmp, "mcp", "1.30.0", ["anyio>=4.5"])
        self.assertEqual(("1.30.0", ["anyio>=4.5"]), self.module.wheel_metadata(wheel))
        empty = self.tmp / "empty-1.0-py3-none-any.whl"
        with zipfile.ZipFile(empty, "w") as archive:
            archive.writestr("empty/__init__.py", "")
        with self.assertRaises(self.module.LockError):
            self.module.wheel_metadata(empty)

    def build(self, overrides: dict[str, str]) -> str:
        wheels = [
            fake_wheel(self.tmp, "semgrep", "1.0.0", ["mcp==1.29.0"]),
            fake_wheel(self.tmp, "mcp", "1.30.0", []),
        ]

        def digests(name, version, context):
            wheel = (
                next(w for w in wheels if w.name.startswith(f"{name}-"))
                if (name != "pip")
                else None
            )
            digest = (
                hashlib.sha256(wheel.read_bytes()).hexdigest() if wheel else "f" * 64
            )
            return name, [digest]

        with (
            mock.patch.object(self.module, "resolve_overridden", return_value=wheels),
            mock.patch.object(self.module, "wheel_digests", side_effect=digests),
        ):
            return self.module.build("1.0.0", "3.12", "26.2.1", None, overrides)

    def test_build_writes_a_verified_lock_that_declares_its_overrides(self) -> None:
        text = self.build({"mcp": "1.30.0"})
        pins, overrides = verify.parse_lock(text)
        self.assertEqual({"mcp": "1.30.0", "pip": "26.2.1", "semgrep": "1.0.0"}, pins)
        self.assertEqual({"mcp": "1.30.0"}, overrides)

    def test_build_refuses_a_closure_whose_conflict_is_undeclared(self) -> None:
        # mcp 1.30.0 conflicts with semgrep's mcp==1.29.0 but is not declared;
        # the declared wcmatch override pins nothing the lock holds.
        with self.assertRaisesRegex(self.module.LockError, "closure check failed"):
            self.build({"wcmatch": "11.2"})

    def test_main_writes_the_lock_or_fails_closed(self) -> None:
        output = self.tmp / "lock.txt"
        argv = [
            "--version",
            "1.0.0",
            "--override",
            "mcp==1.30.0",
            "--output",
            str(output),
        ]
        with mock.patch.object(self.module, "build", return_value="lock\n") as build:
            self.assertEqual(0, self.module.main(argv))
        self.assertEqual("lock\n", output.read_text(encoding="utf-8"))
        self.assertEqual({"mcp": "1.30.0"}, build.call_args.args[4])
        error = self.module.LockError("no")
        with mock.patch.object(self.module, "build", side_effect=error):
            self.assertEqual(1, self.module.main(argv))

    def test_main_refuses_an_output_outside_the_allowed_roots(self) -> None:
        """SonarCloud pythonsecurity:S8707: --output is contained in the locks
        directory or the system temporary directory, checked before building."""
        argv = ["--version", "1.0.0", "--output", "/usr/l9-semgrep-lock.txt"]
        with mock.patch.object(
            self.module, "build", side_effect=AssertionError("built")
        ):
            self.assertEqual(2, self.module.main(argv))

    def test_parse_overrides_canonicalises_names(self) -> None:
        self.assertEqual(
            {"ruamel-yaml": "0.19.1"},
            self.module.parse_overrides(["ruamel.yaml==0.19.1"]),
        )


if __name__ == "__main__":
    unittest.main()

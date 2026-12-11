"""Core-run Biome check (``.github/actions/run-biome-check``).

The executable is a shim with a chosen exit code, so these tests pin the exit
class contract without network or a real Biome: ``0`` pass, ``1`` findings
(advisory exit 0; blocking exit 1 after the record is written), anything else
or an unstartable file is a Core infrastructure failure (non-zero in every
mode). They also pin that Core never captures or parses Biome's report.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ACTION = ROOT / ".github" / "actions" / "run-biome-check"
RUN = ACTION / "check_biome.py"
REPORT = Path(".l9") / "runtime" / "biome-check.json"


class RunBiomeCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.workspace = self.tmp / "workspace"
        self.workspace.mkdir()
        self.summary = self.tmp / "summary.md"

    def _biome(self, exit_code: int) -> Path:
        shim = self.tmp / f"biome-{exit_code}"
        shim.write_text(
            "#!/usr/bin/env bash\n"
            'echo "$@" > "$(dirname "$0")/argv"\n'
            f"exit {exit_code}\n",
            encoding="utf-8",
        )
        shim.chmod(0o755)
        return shim

    def _configured(self) -> None:
        (self.workspace / "biome.json").write_text(
            '{\n  "$schema": "https://biomejs.dev/schemas/2.5.8/schema.json"\n}\n',
            encoding="utf-8",
        )

    def _run(
        self, *args: str, extra_env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, **(extra_env or {}))
        env["GITHUB_WORKSPACE"] = str(self.workspace)
        env["GITHUB_STEP_SUMMARY"] = str(self.summary)
        return subprocess.run(
            [sys.executable, "-I", str(RUN), *args],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )

    def _record(self) -> dict[str, object]:
        return json.loads((self.workspace / REPORT).read_text(encoding="utf-8"))

    def test_no_biome_config_is_not_applicable_without_an_executable(self) -> None:
        proc = self._run("--mode", "advisory")
        self.assertEqual(0, proc.returncode, proc.stderr)
        record = self._record()
        self.assertEqual("not_applicable", record["status"])
        self.assertIsNone(record["biome_exit_code"])
        self.assertIn("not_applicable", self.summary.read_text(encoding="utf-8"))

    def test_biome_jsonc_counts_as_configuration(self) -> None:
        (self.workspace / "biome.jsonc").write_text("{}\n", encoding="utf-8")
        proc = self._run("--mode", "advisory", "--executable", str(self._biome(0)))
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual("pass", self._record()["status"])

    def test_clean_run_records_pass_and_uses_biomes_own_reporter(self) -> None:
        self._configured()
        biome = self._biome(0)
        proc = self._run("--mode", "advisory", "--executable", str(biome))
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual(
            {"status": "pass", "biome_exit_code": 0},
            {key: self._record()[key] for key in ("status", "biome_exit_code")},
        )
        argv = (self.tmp / "argv").read_text(encoding="utf-8").split()
        self.assertEqual(["ci", "--reporter=github", "."], argv)

    def test_format_and_lint_checks_only_disable_the_other_tools(self) -> None:
        self._configured()
        expected = {
            "format": [
                "--linter-enabled=false",
                "--assist-enabled=false",
                "--no-errors-on-unmatched",
            ],
            "lint": [
                "--formatter-enabled=false",
                "--assist-enabled=false",
                "--no-errors-on-unmatched",
            ],
        }
        for checks, flags in expected.items():
            with self.subTest(checks=checks):
                proc = self._run(
                    "--mode",
                    "blocking",
                    "--checks",
                    checks,
                    "--executable",
                    str(self._biome(1)),
                )
                self.assertEqual(1, proc.returncode, proc.stderr)
                argv = (self.tmp / "argv").read_text(encoding="utf-8").split()
                self.assertEqual(["ci", "--reporter=github", *flags, "."], argv)
                self.assertFalse(any(a.endswith("=true") for a in argv))
                self.assertEqual(checks, self._record()["checks"])
                self.assertIn(
                    f"### Biome {checks} (Core, blocking)",
                    self.summary.read_text("utf-8"),
                )

    def test_formatting_findings_in_advisory_mode_never_fail(self) -> None:
        self._configured()
        proc = self._run(
            "--mode",
            "advisory",
            "--checks",
            "format",
            "--executable",
            str(self._biome(1)),
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual("findings", self._record()["status"])

    def test_unknown_checks_value_is_refused(self) -> None:
        self._configured()
        proc = self._run(
            "--mode",
            "blocking",
            "--checks",
            "style",
            "--executable",
            str(self._biome(0)),
        )
        self.assertEqual(2, proc.returncode)
        self.assertIn("checks 'style' is not supported", proc.stderr)

    def test_findings_are_recorded_and_advisory_exits_zero(self) -> None:
        self._configured()
        proc = self._run(
            "--mode",
            "advisory",
            "--executable",
            str(self._biome(1)),
            "--provider-version",
            "2.5.8",
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        record = self._record()
        self.assertEqual("findings", record["status"])
        self.assertEqual(1, record["biome_exit_code"])
        self.assertEqual("2.5.8", record["provider_version"])

    def test_biome_crash_exit_is_an_infrastructure_failure(self) -> None:
        self._configured()
        proc = self._run("--mode", "advisory", "--executable", str(self._biome(101)))
        self.assertEqual(3, proc.returncode)
        self.assertEqual("error", self._record()["status"])
        self.assertEqual(101, self._record()["biome_exit_code"])

    def test_missing_executable_is_an_infrastructure_failure(self) -> None:
        self._configured()
        for executable in ("", str(self.tmp / "absent"), "relative/biome"):
            with self.subTest(executable=executable):
                proc = self._run("--mode", "advisory", "--executable", executable)
                self.assertEqual(3, proc.returncode)
                self.assertIn("infrastructure failure", proc.stderr)

    def test_executable_outside_the_install_roots_is_refused(self) -> None:
        """SonarCloud pythonsecurity:S8701: the executable must resolve under
        $RUNNER_TEMP or the system temporary directory, where install-biome
        puts it; anything else is refused before it can run."""
        self._configured()
        env = {"RUNNER_TEMP": str(self.tmp / "runner-temp")}
        outside = "/usr/bin/env"  # a real executable outside both roots
        proc = self._run("--mode", "advisory", "--executable", outside, extra_env=env)
        self.assertEqual(3, proc.returncode)
        self.assertIn("infrastructure failure", proc.stderr)
        self.assertFalse((self.tmp / "argv").exists())

    def test_corrupt_executable_is_an_infrastructure_failure(self) -> None:
        self._configured()
        corrupt = self.tmp / "biome-corrupt"
        corrupt.write_bytes(b"\x7fELF\x02\x01\x01\x00garbage-not-a-program")
        corrupt.chmod(0o755)
        proc = self._run("--mode", "advisory", "--executable", str(corrupt))
        self.assertEqual(3, proc.returncode, proc.stderr)

    def test_undefined_mode_is_refused(self) -> None:
        self._configured()
        for mode in ("shadow", "disabled", "strict", ""):
            with self.subTest(mode=mode):
                proc = self._run("--mode", mode, "--executable", str(self._biome(0)))
                self.assertEqual(2, proc.returncode)
                self.assertIn("defined modes: advisory, blocking", proc.stderr)

    def test_blocking_mode_passes_a_clean_run(self) -> None:
        self._configured()
        proc = self._run("--mode", "blocking", "--executable", str(self._biome(0)))
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual("pass", self._record()["status"])
        self.assertIn("### Biome (Core, blocking)", self.summary.read_text("utf-8"))

    def test_blocking_mode_fails_on_findings_after_recording_them(self) -> None:
        self._configured()
        proc = self._run("--mode", "blocking", "--executable", str(self._biome(1)))
        self.assertEqual(1, proc.returncode, proc.stderr)
        record = self._record()
        self.assertEqual(
            {"status": "findings", "biome_exit_code": 1, "mode": "blocking"},
            {key: record[key] for key in ("status", "biome_exit_code", "mode")},
        )
        self.assertIn("::error title=Biome (blocking)", proc.stdout)
        self.assertIn("findings", self.summary.read_text("utf-8"))

    def test_blocking_mode_keeps_infrastructure_failures_fatal(self) -> None:
        self._configured()
        proc = self._run("--mode", "blocking", "--executable", str(self._biome(101)))
        self.assertEqual(3, proc.returncode)
        self.assertEqual("error", self._record()["status"])

    def test_blocking_mode_is_not_applicable_without_a_config(self) -> None:
        proc = self._run("--mode", "blocking")
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual("not_applicable", self._record()["status"])

    def test_symlinked_report_directory_cannot_write_outside(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.workspace / ".l9").symlink_to(outside, target_is_directory=True)
        for configured in (False, True):
            with self.subTest(configured=configured):
                if configured:
                    self._configured()
                proc = self._run(
                    "--mode", "advisory", "--executable", str(self._biome(0))
                )
                self.assertEqual(2, proc.returncode, proc.stderr)
                self.assertIn("escapes the workspace", proc.stderr)
                self.assertEqual([], sorted(outside.rglob("*")))

    def test_symlinked_report_file_cannot_write_outside(self) -> None:
        outside = self.tmp / "outside.json"
        report = self.workspace / REPORT
        report.parent.mkdir(parents=True)
        report.symlink_to(outside)
        proc = self._run("--mode", "advisory")
        self.assertEqual(2, proc.returncode, proc.stderr)
        self.assertFalse(outside.exists())

    def test_root_outside_the_workspace_is_refused(self) -> None:
        proc = self._run("--mode", "advisory", "--root", "..")
        self.assertNotEqual(0, proc.returncode)
        self.assertIn("escapes the workspace", proc.stderr)


class NoReportParsingTests(unittest.TestCase):
    """Core passes Biome's output through; it never reads it."""

    def test_run_does_not_capture_or_parse_biome_output(self) -> None:
        text = RUN.read_text(encoding="utf-8")
        for token in ("capture_output", "PIPE", "check_output", "--reporter=json"):
            with self.subTest(token=token):
                self.assertNotIn(token, text)

    def test_action_is_a_local_leaf_with_no_nested_remote_edge(self) -> None:
        action = yaml.safe_load((ACTION / "action.yml").read_text(encoding="utf-8"))
        self.assertEqual("composite", action["runs"]["using"])
        self.assertEqual("advisory", action["inputs"]["mode"]["default"])
        for step in action["runs"]["steps"]:
            self.assertNotIn("uses", step)
        # The status output is written before the step exits, so a blocking
        # failure still reaches the job summary.
        run = action["runs"]["steps"][0]["run"]
        self.assertIn("|| rc=$?", run)
        self.assertLess(run.index('echo "status='), run.index('exit "${rc}"'))
        self.assertNotIn("l9-biome-scan", (ACTION / "action.yml").read_text("utf-8"))


def _load_module():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("check_biome", RUN)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {RUN}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CheckSelectionInProcessTests(unittest.TestCase):
    """The same contract through ``main()`` directly, in this interpreter."""

    def setUp(self) -> None:
        self.module = _load_module()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "biome.json").write_text("{}\n", encoding="utf-8")
        self.summary = self.tmp / "summary.md"
        self.biome = self.tmp / "biome"
        self.biome.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        self.biome.chmod(0o755)
        patcher = unittest.mock.patch.dict(
            os.environ,
            {
                "GITHUB_WORKSPACE": str(self.tmp),
                "GITHUB_STEP_SUMMARY": str(self.summary),
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _main(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.module.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_lint_findings_block_and_name_the_check(self) -> None:
        code, out, _ = self._main(
            "--mode", "blocking", "--checks", "lint", "--executable", str(self.biome)
        )
        self.assertEqual(1, code)
        self.assertIn("::error title=Biome (blocking)::", out)
        record = json.loads((self.tmp / REPORT).read_text(encoding="utf-8"))
        self.assertEqual(("lint", "findings"), (record["checks"], record["status"]))
        self.assertIn(
            "### Biome lint (Core, blocking)", self.summary.read_text("utf-8")
        )

    def test_format_findings_are_advisory(self) -> None:
        code, out, _ = self._main(
            "--mode", "advisory", "--checks", "format", "--executable", str(self.biome)
        )
        self.assertEqual(0, code)
        self.assertIn("::notice title=Biome (advisory)::", out)
        self.assertIn(
            "### Biome format (Core, advisory)", self.summary.read_text("utf-8")
        )

    def test_unknown_checks_value_is_refused_before_any_write(self) -> None:
        code, _, err = self._main("--mode", "blocking", "--checks", "style")
        self.assertEqual(2, code)
        self.assertIn("checks 'style' is not supported", err)
        self.assertFalse((self.tmp / REPORT).exists())

    def test_every_check_only_disables_tools(self) -> None:
        self.assertEqual((), self.module.CHECKS["all"])
        for flags in self.module.CHECKS.values():
            self.assertFalse(any(flag.endswith("=true") for flag in flags))


if __name__ == "__main__":
    unittest.main()

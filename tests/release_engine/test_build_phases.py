"""Release ``--phases run`` executes each make phase as its own invocation.

Regression witness for the release-friction defect seen on
Quantum-L9/Enrichment.Inference.Engine PR #584 (commit d873c06): consumer
Repo.mk files resolve the interpreter at parse time,

    PYTHON := $(shell if [ -x .venv/bin/python ]; then ...; else python3; fi)

and the make-v1/make-v2 ABI assumes one Make invocation per phase, which is how
central Core CI runs it. ``build.run_phases`` used to run
``make setup validate check test`` as ONE invocation: Make read Repo.mk once,
before ``repo-setup`` created ``.venv``, so every later phase ran under the
system interpreter. Each fixture here resolves ``PYTHON`` with ``:=`` exactly
like that and fails any post-setup phase that did not see the virtual
environment setup created.

The fixtures use the released facade bytes (``render_facade``) unchanged, so the
witness exercises the make-v1 and make-v2 ABIs as consumers stamp them.
"""

from __future__ import annotations

import contextlib
import io
import os
import pathlib
import re
import sys
import textwrap
import unittest
import unittest.mock as mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from support import REPOSITORY, FakeGitHub, Fixture, python_project, temporary  # noqa: E402

from l9_release import build  # noqa: E402
from l9_release.__main__ import run  # noqa: E402
from l9_release.errors import ReleaseRefused  # noqa: E402
from l9_repo.contract import render_facade  # noqa: E402

# The parse-time interpreter resolution consumer Repo.mk files use (EIE before
# d873c06, l9-repo-template Repo.mk). `:=` is deliberate: it is the defect's
# trigger and must keep working under the release engine.
REPO_MK_HEAD = textwrap.dedent(
    """\
    PYTHON := $(shell if [ -x "$(CURDIR)/.venv/bin/python" ]; then printf '%s' "$(CURDIR)/.venv/bin/python"; else printf '%s' system-python3; fi)
    VENV_PYTHON := $(CURDIR)/.venv/bin/python
    PHASE_LOG ?= /dev/null
    FAIL_PHASE ?=

    define phase
    	@test "$(FAIL_PHASE)" != "$(1)" || { echo "$(1): induced failure" >&2; exit 7; }
    	@test "$(PYTHON)" = "$(VENV_PYTHON)" || { echo "$(1): PYTHON resolved to $(PYTHON) before setup created .venv" >&2; exit 3; }
    	@printf '%s %s %s\\n' "$(1)" "$$("$(PYTHON)")" "$$(cat marker.txt)" >> "$(PHASE_LOG)"
    endef

    .PHONY: repo-setup repo-validate repo-check repo-test repo-test-fast

    repo-setup:
    	@test "$(FAIL_PHASE)" != "setup" || { echo "setup: induced failure" >&2; exit 7; }
    	@mkdir -p .venv/bin
    	@printf '#!/bin/sh\\necho venv-python\\n' > .venv/bin/python
    	@chmod +x .venv/bin/python
    	@printf 'setup %s %s\\n' "$(PYTHON)" "$$(cat marker.txt)" >> "$(PHASE_LOG)"

    repo-validate:
    	$(call phase,validate)

    repo-check:
    	$(call phase,check)

    repo-test:
    	$(call phase,test)

    repo-test-fast:
    	$(call phase,test-fast)
    """
)


VENV = "venv-python"


def consumer(fixture: Fixture, facade: str, marker: str) -> str:
    """Commit a python-uv consumer with ``facade`` and a parse-time PYTHON."""

    python_project(fixture, "1.0.0")
    fixture.write("Makefile", render_facade(facade).decode("utf-8"))
    fixture.write("Repo.mk", REPO_MK_HEAD)
    fixture.write("marker.txt", marker + "\n")
    fixture.write(".gitignore", ".venv/\n")
    return fixture.commit(f"{facade} consumer {marker}")


class SeparatePhaseInvocationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = temporary()
        self.addCleanup(self._tmp.cleanup)
        self.base = pathlib.Path(self._tmp.name)
        self.fixture = Fixture(self.base)
        self.log = self.base / "phases.log"
        patcher = mock.patch.dict(
            os.environ,
            {**self.fixture.env(), "PHASE_LOG": str(self.log), "FAIL_PHASE": ""},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def phases(self, commit: str, scratch: str = "scratch") -> list[list[str]]:
        build.run_phases(self.fixture.work, commit, 0, self.base / scratch)
        return [line.split() for line in self.log.read_text().splitlines()]

    def test_make_v1_phases_after_setup_use_the_established_venv(self) -> None:
        head = consumer(self.fixture, "make-v1", "rev-a")
        self.assertEqual(
            [
                ["setup", "system-python3", "rev-a"],
                ["validate", VENV, "rev-a"],
                ["check", VENV, "rev-a"],
                ["test", VENV, "rev-a"],
            ],
            self.phases(head),
        )

    def test_make_v2_runs_the_full_test_phase_not_test_fast(self) -> None:
        head = consumer(self.fixture, "make-v2", "rev-a")
        self.assertEqual(
            ["setup", "validate", "check", "test"],
            [entry[0] for entry in self.phases(head)],
        )

    def test_each_phase_is_its_own_make_invocation_in_order(self) -> None:
        head = consumer(self.fixture, "make-v1", "rev-a")
        calls: list[list[str]] = []
        real = build.subprocess.run

        def spy(command, *args, **kwargs):  # type: ignore[no-untyped-def]
            if command and command[0] == "make":
                calls.append(list(command))
            return real(command, *args, **kwargs)

        with mock.patch.object(build.subprocess, "run", side_effect=spy):
            self.phases(head)
        self.assertEqual([["make", phase] for phase in build.PHASES], calls)

    def test_phases_share_one_checkout_at_the_exact_revision(self) -> None:
        first = consumer(self.fixture, "make-v1", "rev-a")
        self.fixture.write("marker.txt", "rev-b\n")
        self.fixture.commit("advance")
        entries = self.phases(first)
        self.assertEqual({"rev-a"}, {entry[2] for entry in entries})
        # One clone: the venv setup created is the one every later phase saw.
        checkouts = [p for p in (self.base / "scratch").iterdir() if p.is_dir()]
        self.assertEqual(["phases"], [p.name for p in checkouts])
        self.assertTrue((self.base / "scratch/phases/.venv/bin/python").is_file())

    def test_a_failing_phase_stops_later_phases_and_refuses(self) -> None:
        head = consumer(self.fixture, "make-v1", "rev-a")
        for failing, ran in (
            ("setup", []),
            ("validate", ["setup"]),
            ("check", ["setup", "validate"]),
            ("test", ["setup", "validate", "check"]),
        ):
            with self.subTest(failing=failing):
                if self.log.exists():
                    self.log.unlink()
                with mock.patch.dict(os.environ, {"FAIL_PHASE": failing}):
                    with self.assertRaisesRegex(
                        ReleaseRefused,
                        rf"(?s)make-v1 phase {failing} failed \(2\).*{failing}: induced failure",
                    ):
                        build.run_phases(
                            self.fixture.work, head, 0, self.base / f"s-{failing}"
                        )
                logged = self.log.read_text().splitlines() if self.log.exists() else []
                self.assertEqual(ran, [line.split()[0] for line in logged])


class PhaseProgressTests(unittest.TestCase):
    """Every phase writes a flushed start line and an end line with its
    duration, even when it fails: a release job cancelled at its time limit
    must still show which phase it was in (run 50926563106 showed none)."""

    def setUp(self) -> None:
        self._tmp = temporary()
        self.addCleanup(self._tmp.cleanup)
        self.base = pathlib.Path(self._tmp.name)
        self.fixture = Fixture(self.base)
        self.log = self.base / "phases.log"
        patcher = mock.patch.dict(
            os.environ,
            {**self.fixture.env(), "PHASE_LOG": str(self.log), "FAIL_PHASE": ""},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def lines(self, head: str, scratch: str) -> list[str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            build.run_phases(self.fixture.work, head, 0, self.base / scratch)
        return out.getvalue().splitlines()

    def test_each_phase_reports_start_and_end_in_order(self) -> None:
        head = consumer(self.fixture, "make-v1", "rev-a")
        lines = self.lines(head, "s")
        expected = []
        for phase in build.PHASES:
            expected += [
                f"make-v1 phase {phase}: started",
                f"make-v1 phase {phase}: ended",
            ]
        self.assertEqual(
            expected, [re.sub(r" after \d+s$", "", line) for line in lines]
        )
        for line in lines[1::2]:
            self.assertRegex(line, r"ended after \d+s$")

    def test_a_failing_phase_still_reports_its_end(self) -> None:
        head = consumer(self.fixture, "make-v1", "rev-a")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"FAIL_PHASE": "check"}):
            with contextlib.redirect_stdout(out):
                with self.assertRaises(ReleaseRefused):
                    build.run_phases(self.fixture.work, head, 0, self.base / "f")
        lines = out.getvalue().splitlines()
        self.assertEqual("make-v1 phase check: started", lines[-2])
        self.assertRegex(lines[-1], r"^make-v1 phase check: ended after \d+s$")
        self.assertNotIn("make-v1 phase test: started", lines)

    def test_progress_is_flushed_as_it_is_printed(self) -> None:
        with mock.patch("builtins.print") as printed:
            build.progress("make-v1 phase test: started")
        printed.assert_called_once_with("make-v1 phase test: started", flush=True)


class ReleaseBuildWithPhasesTests(unittest.TestCase):
    """``build --phases run`` end to end: phases, then two reproducible rounds."""

    def setUp(self) -> None:
        self._tmp = temporary()
        self.addCleanup(self._tmp.cleanup)
        self.base = pathlib.Path(self._tmp.name)
        self.fixture = Fixture(self.base)
        self.log = self.base / "phases.log"
        patcher = mock.patch.dict(
            os.environ,
            {**self.fixture.env(), "PHASE_LOG": str(self.log), "FAIL_PHASE": ""},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, label: str) -> pathlib.Path:
        out = self.base / f"dist-{label}"
        code = run(
            [
                "--workspace",
                str(self.fixture.work),
                "--repository",
                REPOSITORY,
                "build",
                "--out",
                str(out),
                "--scratch",
                str(self.base / f"scratch-{label}"),
                "--phases",
                "run",
            ],
            transport=FakeGitHub(),
        )
        self.assertEqual(0, code)
        return out

    def test_two_builds_of_one_revision_are_byte_identical(self) -> None:
        consumer(self.fixture, "make-v1", "rev-a")
        first = self.build("1")
        second = self.build("2")
        names = sorted(p.name for p in first.iterdir())
        self.assertEqual(names, sorted(p.name for p in second.iterdir()))
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(
                    (first / name).read_bytes(), (second / name).read_bytes()
                )
        self.assertEqual(
            ["setup", "validate", "check", "test"] * 2,
            [line.split()[0] for line in self.log.read_text().splitlines()],
        )

    def test_a_failing_phase_produces_no_artifacts(self) -> None:
        consumer(self.fixture, "make-v1", "rev-a")
        out = self.base / "dist"
        with mock.patch.dict(os.environ, {"FAIL_PHASE": "check"}):
            with self.assertRaisesRegex(ReleaseRefused, "make-v1 phase check"):
                run(
                    [
                        "--workspace",
                        str(self.fixture.work),
                        "--repository",
                        REPOSITORY,
                        "build",
                        "--out",
                        str(out),
                        "--scratch",
                        str(self.base / "scratch"),
                        "--phases",
                        "run",
                    ],
                    transport=FakeGitHub(),
                )
        self.assertFalse(out.exists() and any(out.iterdir()))


if __name__ == "__main__":
    unittest.main()

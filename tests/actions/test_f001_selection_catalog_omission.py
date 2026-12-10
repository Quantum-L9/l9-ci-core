"""F-001 regression: a scoped test phase runs every affected test, including one
outside the consumer's literal fast catalog (CCVC campaign,
docs/campaigns/ccvc/F001-COUNTEREXAMPLE.md, fixed by
docs/campaigns/ccvc/L3-AUTHORITATIVE-SELECTOR.md).

The required test phase of a make-v2 consumer on a judged event is
``make test-fast``, whose recipe names a literal list of test paths (the
consumer's catalog; Cursor-Governance's ``REPO_TEST_FAST_PATHS``). On a
``pull_request`` or ``merge_group`` Core's ``tools/pr_test_scope.py`` selects
the test files the change can affect, and the runner hands pytest an argsfile
through ``PYTEST_ADDOPTS``. Before CCVC L3 the argsfile only carried
``--ignore``, ``--deselect`` and ``--no-cov``: it could remove tests from what
the recipe names, never add one, so a selected test file outside the catalog
was never collected and a defect only that test sees passed the phase. Since
L3 the argsfile names every selected file positionally, so the selection is
the test set.

The consumer here is a git repository built per test with a ``Makefile``
whose ``test-fast`` names only ``tests/fast`` and whose ``test`` names
``tests``. Core's own CI interpreter has no pytest (its suite is unittest), so
the recipes run ``STAND_IN``, a stand-in for pytest that applies the same path
semantics: positional paths are collected (a directory recursively for
``test_*.py``), ``@argsfile`` is expanded, ``--ignore`` and ``--deselect``
remove files, a run that collects nothing exits 5 with ``no tests ran``, and a
failing test exits 1. Each run appends the files it collected to a record.
The local reproduction against a real Cursor-Governance checkout with real
pytest is in the campaign document.

* ``ScopedPhaseOmissionTests.test_scoped_required_phase_runs_every_affected_test``
  is the F-001 acceptance test. It was committed (#514) as a strict
  ``unittest.expectedFailure`` while the omission existed; L3 made it pass and
  removed the marker, so it is now an ordinary regression test.
* The two other tests pin the selector marking the out-of-catalog test as
  affected, and an unscoped run of the whole suite failing on the defect, so
  the scoped run's result is the selection's and not a stand-in artifact.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"
REPOSITORY = "Quantum-L9/F001-Witness-Consumer"
CATALOG = "tests/fast"
OUT_OF_CATALOG = "tests/slow/test_slow.py"


def _load_runner():
    spec = importlib.util.spec_from_file_location("l9_verify_f001", RUNNER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = _load_runner()

# A stand-in for pytest's path handling, written into the consumer. It reads
# its positional paths and PYTEST_ADDOPTS (with @argsfile expansion), removes
# --ignore and --deselect targets, records what it collected, and runs every
# test_* function of each collected file.
STAND_IN = textwrap.dedent(
    """\
    import json, os, runpy, shlex, sys
    from pathlib import Path

    root = Path.cwd().resolve()
    sys.path.insert(0, str(root))

    def expand(tokens):
        out = []
        for token in tokens:
            if token.startswith("@"):
                out.extend(
                    line.strip()
                    for line in Path(token[1:]).read_text().splitlines()
                    if line.strip()
                )
            else:
                out.append(token)
        return out

    args = sys.argv[1:] + expand(shlex.split(os.environ.get("PYTEST_ADDOPTS", "")))
    paths, ignored, deselected = [], set(), set()
    for arg in args:
        if arg.startswith("--ignore="):
            ignored.add((root / arg.split("=", 1)[1]).resolve())
        elif arg.startswith("--deselect="):
            deselected.add((root / arg.split("=", 1)[1].split("::")[0]).resolve())
        elif not arg.startswith("-"):
            paths.append((root / arg).resolve())

    collected = []
    for path in paths:
        files = sorted(path.rglob("test_*.py")) if path.is_dir() else [path]
        for file in files:
            if file in ignored or file in deselected or file in collected:
                continue
            if any(parent in ignored for parent in file.parents):
                continue
            collected.append(file)

    names = [file.relative_to(root).as_posix() for file in collected]
    with open(os.environ["F001_COLLECTED"], "a", encoding="utf-8") as record:
        record.write(json.dumps(names) + "\\n")
    if not collected:
        print("no tests ran in 0.00s")
        sys.exit(5)
    failed = 0
    for file in collected:
        namespace = runpy.run_path(str(file))
        for name, function in sorted(namespace.items()):
            if name.startswith("test_") and callable(function):
                try:
                    function()
                    print(f"PASSED {file.relative_to(root).as_posix()}::{name}")
                except AssertionError as error:
                    failed += 1
                    print(f"FAILED {file.relative_to(root).as_posix()}::{name} {error}")
    sys.exit(1 if failed else 0)
    """
)

MAKEFILE = textwrap.dedent(
    f"""\
    PY ?= python3
    test-fast:
    \t$(PY) stand_in.py {CATALOG}
    test:
    \t$(PY) stand_in.py tests
    """
)

FILES = {
    "stand_in.py": STAND_IN,
    "Makefile": MAKEFILE,
    "pkg/__init__.py": "",
    "pkg/core.py": "def value():\n    return 1\n",
    # In the catalog and affected by pkg/core.py; passes before and after.
    "tests/fast/test_fast.py": (
        "from pkg import core\n\n\ndef test_value_is_an_int():\n"
        "    assert isinstance(core.value(), int)\n"
    ),
    # In the catalog and not affected: the scope ignores it.
    "tests/fast/test_other.py": "def test_other():\n    assert True\n",
    # Outside the catalog and affected by pkg/core.py; the only test that sees
    # the defect.
    OUT_OF_CATALOG: (
        "from pkg import core\n\n\ndef test_value_is_one():\n"
        "    assert core.value() == 1, core.value()\n"
    ),
}

DEFECT = "def value():\n    return 2\n"


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


class ScopedPhaseOmissionTests(unittest.TestCase):
    """A consumer change whose only failing affected test sits outside the
    literal catalog the required ``test-fast`` phase names."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.temp = Path(directory.name)
        self.workspace = self.temp / "consumer"
        self.workspace.mkdir()
        for name, text in FILES.items():
            target = self.workspace / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        git(self.workspace, "init", "-q")
        identity = ("-c", "user.name=f001", "-c", "user.email=f001@example.invalid")
        git(self.workspace, "add", "-A")
        git(self.workspace, *identity, "commit", "-q", "-m", "base")
        self.base = git(self.workspace, "rev-parse", "HEAD")
        (self.workspace / "pkg" / "core.py").write_text(DEFECT, encoding="utf-8")
        git(self.workspace, *identity, "commit", "-q", "-am", "defect")

        self.collected = self.temp / "collected.jsonl"
        self.collected.write_text("", encoding="utf-8")
        event = self.temp / "event.json"
        event.write_text(
            json.dumps({"pull_request": {"base": {"sha": self.base}}}),
            encoding="utf-8",
        )
        policy = self.temp / "pr-test-scope.json"
        policy.write_text(
            json.dumps(
                {
                    "schema": "l9.pr-test-scope/v1",
                    "kill_switch": False,
                    "repositories": {REPOSITORY: {"mode": "on"}},
                }
            ),
            encoding="utf-8",
        )
        summary = self.temp / "summary.md"
        summary.write_text("", encoding="utf-8")
        environ = unittest.mock.patch.dict(
            os.environ,
            {
                "GITHUB_EVENT_NAME": "pull_request",
                "GITHUB_EVENT_PATH": str(event),
                "GITHUB_STEP_SUMMARY": str(summary),
                "RUNNER_TEMP": str(self.temp),
                "PYTEST_ADDOPTS": "",
                "PY": sys.executable,
                "F001_COLLECTED": str(self.collected),
            },
        )
        environ.start()
        self.addCleanup(environ.stop)
        policy_patch = unittest.mock.patch.object(runner, "TEST_SCOPE_POLICY", policy)
        policy_patch.start()
        self.addCleanup(policy_patch.stop)

    def collected_files(self) -> list[list[str]]:
        return [
            json.loads(line)
            for line in self.collected.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_selector_marks_the_out_of_catalog_test_affected(self) -> None:
        """Core's real selector selects the out-of-catalog test: the omission
        is not a selection miss."""

        decision = runner.compute_test_scope(self.workspace, self.base)
        self.assertEqual(decision["mode"], "scoped", decision)
        self.assertIn(OUT_OF_CATALOG, decision["selected"])
        self.assertIn("tests/fast/test_fast.py", decision["selected"])
        self.assertIn("tests/fast/test_other.py", decision["ignored"])
        self.assertFalse(OUT_OF_CATALOG.startswith(f"{CATALOG}/"))

    def test_unscoped_full_suite_detects_the_defect(self) -> None:
        """Control: the whole suite collects the out-of-catalog test and fails,
        so a green scoped phase is the omission and not the stand-in."""

        with self.assertRaises(runner.PhaseError):
            runner.run_phase("test", ["make", "test"], self.workspace)
        self.assertIn(OUT_OF_CATALOG, self.collected_files()[-1])

    def test_scoped_required_phase_runs_every_affected_test(self) -> None:
        """F-001 acceptance: the scoped required phase must collect every test
        file the scope selected, and so fail on the defect.

        Before CCVC L3 the runner planned ``scoped`` with an argsfile that could
        only subtract from ``make test-fast``'s literal catalog: the phase
        collected ``tests/fast/test_fast.py`` alone and passed, while the
        selected ``tests/slow/test_slow.py`` would fail. The argsfile now names
        the selection positionally, so the phase collects it and fails.
        """

        record: dict[str, object] = {}
        scope = runner.plan_test_scope(self.workspace, REPOSITORY, os.environ, record)
        self.assertEqual(scope[0], "scoped", record)
        self.assertEqual("authoritative", record["selection"])
        selected = record["selected_paths"]
        assert isinstance(selected, list)
        self.assertIn(OUT_OF_CATALOG, selected)

        failed = False
        try:
            runner.run_test_phase(
                "test-fast", ["make", "test-fast"], self.workspace, None, scope
            )
        except runner.PhaseError:
            failed = True
        collected = {name for run in self.collected_files() for name in run}
        self.assertEqual(
            sorted(set(selected) - collected),
            [],
            "selected test files the required phase never collected",
        )
        self.assertTrue(failed, "the required phase passed over the defect")


if __name__ == "__main__":
    unittest.main()

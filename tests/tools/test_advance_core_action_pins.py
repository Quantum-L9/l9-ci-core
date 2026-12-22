"""``tools/advance_core_action_pins.py``: the mechanical second step of a Core
action change (AGENTS.md §16)."""

from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "advance_core_action_pins.py"
ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"

spec = importlib.util.spec_from_file_location("advance_core_action_pins", TOOL)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

OLD = "a" * 40
OTHER = "b" * 40
NEW = "c" * 40
SAMPLE = f"""name: sample
jobs:
  analyze:
    steps:
      - id: consumer
        # CORE_ACTIONS_PIN
        uses: Quantum-L9/l9-ci-core/.github/actions/resolve-consumer-metadata@{OLD}
      - uses: Quantum-L9/l9-ci-core/.github/actions/install-biome@{OTHER}  # toolchain
      - uses: actions/setup-python@5fda3b95a4ea91299a34e894583c3862153e4b97 # v7.0.0
      - uses: Quantum-L9/l9-ci-sdk/.github/workflows/l9-biome-scan.yml@{OLD}
"""


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = module.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class RewriteTests(unittest.TestCase):
    def test_rewrites_only_core_action_pins(self) -> None:
        text, changed = module.rewrite(SAMPLE, NEW)
        self.assertEqual([(7, OLD), (8, OTHER)], [(n, o) for n, o, _ in changed])
        self.assertIn(f"resolve-consumer-metadata@{NEW}\n", text)
        self.assertIn(f"install-biome@{NEW}  # toolchain\n", text)
        # Comments, external actions and SDK workflow references are untouched.
        self.assertIn("# CORE_ACTIONS_PIN", text)
        self.assertIn(
            "actions/setup-python@5fda3b95a4ea91299a34e894583c3862153e4b97", text
        )
        self.assertIn(f"l9-biome-scan.yml@{OLD}", text)

    def test_rewrite_is_idempotent(self) -> None:
        once, _ = module.rewrite(SAMPLE, NEW)
        twice, changed = module.rewrite(once, NEW)
        self.assertEqual(once, twice)
        self.assertEqual([], changed)


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.workflow = self.tmp / "org-ci.yml"
        self.workflow.write_text(SAMPLE, encoding="utf-8")

    def test_check_reports_drift_and_passes_once_uniform(self) -> None:
        code, out, _ = run(NEW, "--workflow", str(self.workflow), "--check")
        self.assertEqual(1, code)
        self.assertIn(f"pinned {OLD}, expected {NEW}", out)
        self.assertEqual(0, run(NEW, "--workflow", str(self.workflow))[0])
        code, out, _ = run(NEW, "--workflow", str(self.workflow), "--check")
        self.assertEqual(0, code, out)
        self.assertIn("all 2 Core action pin(s)", out)

    def test_dry_run_writes_nothing(self) -> None:
        code, out, _ = run(NEW, "--workflow", str(self.workflow), "--dry-run")
        self.assertEqual(0, code)
        self.assertIn("2 pin(s) would change", out)
        self.assertEqual(SAMPLE, self.workflow.read_text(encoding="utf-8"))

    def test_floating_or_short_references_are_refused(self) -> None:
        for bad in ("main", "v2", OLD[:12], OLD.upper()):
            with self.subTest(sha=bad):
                code, _, err = run(bad, "--workflow", str(self.workflow))
                self.assertEqual(2, code)
                self.assertIn("40 lowercase hex", err)
        self.assertEqual(SAMPLE, self.workflow.read_text(encoding="utf-8"))

    def test_floating_core_reference_is_reported_and_fails_every_mode(self) -> None:
        """A `@main` edge must be seen and rejected, never skipped (Codex P2)."""
        text = SAMPLE.replace(f"install-biome@{OTHER}", "install-biome@main")
        self.workflow.write_text(text, encoding="utf-8")
        self.assertEqual([(8, "main")], module.floating(text))
        for extra in ((), ("--check",), ("--dry-run",)):
            with self.subTest(mode=extra or ("rewrite",)):
                code, out, _ = run(NEW, "--workflow", str(self.workflow), *extra)
                self.assertEqual(1, code)
                self.assertIn("'main' is not a full lowercase SHA", out)
        # Nothing was rewritten around the offending edge.
        self.assertEqual(text, self.workflow.read_text(encoding="utf-8"))

    def test_workflow_without_core_pins_is_an_error(self) -> None:
        empty = self.tmp / "none.yml"
        empty.write_text("name: none\n", encoding="utf-8")
        code, _, err = run(NEW, "--workflow", str(empty))
        self.assertEqual(2, code)
        self.assertIn("carries no Core action pin", err)


class LiveWorkflowTests(unittest.TestCase):
    def test_org_ci_pins_are_discoverable(self) -> None:
        """Every ``uses:`` of a Core action in org-ci.yml matches the tool's
        pattern, so an advance never silently skips one."""
        text = ORG_CI.read_text(encoding="utf-8")
        expected = sum(
            1
            for line in text.splitlines()
            if "uses:" in line and "Quantum-L9/l9-ci-core/.github/actions/" in line
        )
        self.assertGreater(expected, 0)
        self.assertEqual(expected, len(module.pins(text)))
        self.assertEqual([], module.floating(text))


# --- Operator decision M13 PIN-1: one hand-written SDK revision ----------------

PIN1_MANIFEST = ".l9/sdk-compatibility.yaml"
PIN1_TOOL = ROOT / "tools" / "render_sdk_pins.py"
PIN1_CANARY = ".github/workflows/promotion-canary.yml"
PIN1_BASE_BEGIN = "# --- base pins leg: begin"
PIN1_BASE_END = "# --- base pins leg: end ---"
#: The mirrors of the default revision on main 01a053cf (path, 1-based line),
#: which the rendered set must at least contain (CTO ASSIGN TESTS-PIN-1).
PIN1_REQUIRED_MIRRORS = frozenset(
    {
        (".github/actions/provision-sdk/action.yml", 21),
        (".github/actions/provision-sdk/provision.py", 19),
        (".github/actions/provision-sdk/lock_runtime.py", 13),
        (".l9/artifact-protocol.yaml", 8),
        (".github/workflows/sdk-contract-check.yml", 39),
        (".github/workflows/sdk-contract-check.yml", 49),
        (".l9/architecture.yaml", 45),
        (".github/workflows/central-semgrep.yml", 251),
        (".github/workflows/nightly-sink.yml", 249),
        (".github/workflows/analyze-semgrep.yml", 244),
        # The compact canary's line (AGENTS.md §62); 4017 before P0 C.2 added
        # the merge_group trigger and the plan's base-SHA input (4025), and
        # P0 C.3 then made the head legs' scanners one job (3123); the P0 C.1
        # pin advance re-renders the base pins leg's siblings ahead of it
        # (3139), and CICV-M62 A-1 adds the head legs' durations upload
        # (3157); CICV-M128 adds a line to the canary ahead of it (3158); the
        # CICV-A promotion to 2a461f9a re-renders the base pins leg's siblings
        # ahead of it (3155); RECEIPT-REUSE (AGENTS.md §76) adds the head legs'
        # reuse step and key ahead of it (3214); CORE-COV adds the head legs'
        # coverage upload, and the render shares the steps the base leg now
        # repeats as anchors, ahead of it (3240); the CORE-COV §16 pin
        # advance to 705ce837 re-renders the base pins leg's siblings ahead of
        # it (3238); PIN-DIRECT's org-ci gate edit re-renders the canary, which
        # now shares three more head-leg steps as anchors ahead of it (3241);
        # compute-once R2 (#681) adds the head legs' delta-base fetch and
        # revision steps ahead of it (3267); CI-TEST-SCOPE's reconciliation
        # (a merge group never reuses; the judge step exports the pinned
        # action's scope policy, F-690-3) adds lines to the head legs ahead of
        # it (3288); RECEIPT-REUSE §78 to §80 (#683, #684, #685) add Core's
        # push branch, the base proof and their steps to the head legs ahead
        # of it (3295); the §16 pin advance to e5f21d72 (which replaces #692's
        # target e72a5c57, a commit main does not contain) re-renders the base
        # pins leg's siblings ahead of it (3292); the §16 pin advance to 98c1b31a
        # (CI-SELECTIVE-REUSE-01, #701) re-renders them again (3293);
        # P2 L-E adds the leg record's runner image and Core revision, and the
        # anchors the re-embedded base legs share, ahead of it (3301).
        (PIN1_CANARY, 3301),
    }
)
#: Test constants that held the default as a literal on main.
PIN1_TEST_CONSTANTS = (
    "tests/provisioning/test_compatibility_manifest.py",
    "tests/provisioning/test_required_cli_probing.py",
    "tests/provisioning/test_sdk_runtime_lock.py",
    "tests/workflows/test_central_semgrep_required_instances.py",
)
PIN1_NEW_REVISION = "0123456789abcdef0123456789abcdef01234567"


def _pin1_default(root: Path) -> str:
    import yaml  # noqa: PLC0415

    data = yaml.safe_load((root / PIN1_MANIFEST).read_text(encoding="utf-8"))
    return str(data["default"]["revision"])


def _pin1_tool():
    if not PIN1_TOOL.is_file():
        raise AssertionError(f"{PIN1_TOOL.relative_to(ROOT)} does not exist (PIN-1)")
    spec = importlib.util.spec_from_file_location("render_sdk_pins", PIN1_TOOL)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pin1_run(root: Path, *extra: str) -> Any:
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(root / "tools" / "render_sdk_pins.py"),
            "--root",
            str(root),
            *extra,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


def _pin1_tracked(root: Path) -> list[str]:
    import subprocess  # noqa: PLC0415

    out = subprocess.run(
        ["git", "-c", "core.quotepath=off", "ls-files", "-z"],
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout
    return [name for name in out.decode("utf-8").split("\0") if name]


def _pin1_copy(destination: Path) -> Path:
    """A plain copy of every tracked file of this checkout (no .git)."""
    import shutil  # noqa: PLC0415

    for name in _pin1_tracked(ROOT):
        source = ROOT / name
        if source.is_symlink() or not source.is_file():
            continue
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    return destination


def _pin1_base_leg_lines(text: str) -> range:
    lines = text.splitlines()
    begin = next(i for i, line in enumerate(lines, 1) if PIN1_BASE_BEGIN in line)
    end = next(i for i, line in enumerate(lines, 1) if PIN1_BASE_END in line)
    return range(begin, end + 1)


def _pin1_expanded_base_leg(text: str) -> list[str]:
    sys.path.insert(0, str(ROOT / "tools"))
    import promotion_canary  # noqa: PLC0415

    return promotion_canary.embedded_base(text).splitlines()


def _pin1_occurrences(
    root: Path, files: list[str], revision: str
) -> set[tuple[str, int]]:
    found = set()
    for name in files:
        if name.startswith("docs/") or name.endswith(".md"):
            continue  # dated prose and history, not configuration
        path = root / name
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if revision in line:
                found.add((name, number))
    return found


class Pin1SingleSourceSdkRevisionTests(unittest.TestCase):
    """M13 PIN-1: ``.l9/sdk-compatibility.yaml`` ``default.revision`` is the only
    hand-written copy of the default SDK revision in l9-ci-core.

    Written failing first by the auditor (CTO ASSIGN TESTS-PIN-1). The contract
    fixed here for the builder:

    - ``tools/render_sdk_pins.py [--root DIR] [--check]`` rewrites every mirror
      from the manifest; ``--check`` writes nothing, exits non-zero on drift and
      names each drifted ``path:line``.
    - ``render_sdk_pins.rendered_locations(root) -> iterable of (path, line)``
      lists the mirrors (repository-relative path, 1-based line).
    - The promotion canary's base leg (``# --- base pins leg`` markers, e.g.
      ``promotion-canary.yml:6982``) is NOT a mirror of the default: it is the
      base side of the comparison, rendered by ``tools/promotion_canary.py``
      from ``origin/main``. ``render_sdk_pins`` never writes inside it, and
      the scan below does not count it.
    - Scan scope: every tracked file except ``docs/**`` and ``*.md`` (dated
      prose and history).
    """

    def test_pin1_an_advance_is_one_manifest_edit_plus_one_render(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = _pin1_copy(Path(directory))
            old = _pin1_default(root)
            manifest = root / PIN1_MANIFEST
            text = manifest.read_text(encoding="utf-8")
            marker = f"default:\n  source: git\n  repository: https://github.com/Quantum-L9/l9-ci-sdk.git\n  revision: {old}\n"
            self.assertIn(marker, text, "the manifest default block moved")
            manifest.write_text(
                text.replace(marker, marker.replace(old, PIN1_NEW_REVISION)),
                encoding="utf-8",
            )
            # The base leg as a runner reads it: in the compact canary (§62) a
            # base step equal to a head step is an alias, so its raw lines
            # follow the head; the steps it stands for must not move.
            canary = (root / PIN1_CANARY).read_text(encoding="utf-8")
            base_before = _pin1_expanded_base_leg(canary)

            rendered = _pin1_run(root)
            self.assertEqual(0, rendered.returncode, rendered.stdout + rendered.stderr)
            checked = _pin1_run(root, "--check")
            self.assertEqual(0, checked.returncode, checked.stdout + checked.stderr)

            for path, line in sorted(PIN1_REQUIRED_MIRRORS):
                with self.subTest(mirror=f"{path}:{line}"):
                    lines = (root / path).read_text(encoding="utf-8").splitlines()
                    self.assertIn(PIN1_NEW_REVISION, lines[line - 1])
                    self.assertNotIn(old, lines[line - 1])
            canary = (root / PIN1_CANARY).read_text(encoding="utf-8")
            base_after = _pin1_expanded_base_leg(canary)
            self.assertEqual(
                base_before, base_after, "the canary base leg is not a mirror"
            )

    def test_pin1_a_hand_edited_mirror_fails_check_naming_file_and_line(self) -> None:
        for path, line in sorted(PIN1_REQUIRED_MIRRORS):
            with (
                self.subTest(mirror=f"{path}:{line}"),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = _pin1_copy(Path(directory))
                target = root / path
                lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
                lines[line - 1] = lines[line - 1].replace(
                    _pin1_default(root), PIN1_NEW_REVISION
                )
                target.write_text("".join(lines), encoding="utf-8")
                checked = _pin1_run(root, "--check")
                self.assertNotEqual(0, checked.returncode)
                self.assertIn(f"{path}:{line}", checked.stdout + checked.stderr)

    def test_pin1_check_passes_on_this_tree(self) -> None:
        checked = _pin1_run(ROOT, "--check")
        self.assertEqual(0, checked.returncode, checked.stdout + checked.stderr)

    def test_pin1_rendered_set_contains_every_required_mirror(self) -> None:
        locations = {(str(p), int(n)) for p, n in _pin1_tool().rendered_locations(ROOT)}
        self.assertEqual(set(), PIN1_REQUIRED_MIRRORS - locations)
        canary = (ROOT / PIN1_CANARY).read_text(encoding="utf-8")
        base = _pin1_base_leg_lines(canary)
        self.assertEqual(
            [],
            [n for p, n in locations if p == PIN1_CANARY and n in base],
            "no mirror inside the canary base leg",
        )

    def test_pin1_no_other_copy_of_the_default_revision_exists(self) -> None:
        default = _pin1_default(ROOT)
        files = _pin1_tracked(ROOT)
        found = _pin1_occurrences(ROOT, files, default)
        locations = {(str(p), int(n)) for p, n in _pin1_tool().rendered_locations(ROOT)}
        canary = (ROOT / PIN1_CANARY).read_text(encoding="utf-8")
        base = {(PIN1_CANARY, n) for n in _pin1_base_leg_lines(canary)}
        stray = sorted(
            (p, n) for p, n in found - locations - base if p != PIN1_MANIFEST
        )
        self.assertEqual([], [f"{p}:{n}" for p, n in stray])

    def test_pin1_test_constants_read_the_manifest(self) -> None:
        default = _pin1_default(ROOT)
        locations = {(str(p), int(n)) for p, n in _pin1_tool().rendered_locations(ROOT)}
        for name in PIN1_TEST_CONSTANTS:
            with self.subTest(module=name):
                lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
                literal = [n for n, line in enumerate(lines, 1) if default in line]
                self.assertEqual(
                    [],
                    [n for n in literal if (name, n) not in locations],
                    f"{name} holds the default as a literal; read {PIN1_MANIFEST}",
                )

    def test_pin1_check_is_a_self_ci_step(self) -> None:
        import yaml  # noqa: PLC0415

        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/self-ci.yml").read_text(encoding="utf-8")
        )
        runs = [
            str(step.get("run", ""))
            for job in workflow["jobs"].values()
            for step in job.get("steps", [])
        ]
        self.assertTrue(
            [
                run
                for run in runs
                if "tools/render_sdk_pins.py" in run and "--check" in run
            ],
            "self-ci.yml has no step running tools/render_sdk_pins.py --check",
        )


if __name__ == "__main__":
    unittest.main()

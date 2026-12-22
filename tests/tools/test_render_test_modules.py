"""``tests/pr-modules.mk`` names every test module once, and stays rendered."""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import render_test_modules as tool  # noqa: E402


class CommittedManifestTests(unittest.TestCase):
    def test_every_test_module_is_in_exactly_one_lane(self) -> None:
        """A new tests/**/test_*.py file fails here until the tool is run.

        There is no third bucket: every module stays on a pull request, and the
        nightly ``test-deep`` reruns the full tree.
        """
        lanes = tool.parse((ROOT / tool.MANIFEST).read_text(encoding="utf-8"))
        classified = lanes[tool.REPO] + lanes[tool.UNIT]
        self.assertEqual(tool.discover(ROOT), sorted(classified))
        self.assertEqual(len(classified), len(set(classified)))

    def test_the_committed_manifest_is_current(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, tool.main(["--check"]))


class RenderTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("a", "b"):
            self.add(f"tests/x/test_{name}.py")
        self.manifest = self.root / tool.MANIFEST
        self.manifest.write_text(
            tool.render({tool.REPO: ["tests/x/test_a.py"], tool.UNIT: ["tests/x/test_b.py"]}),
            encoding="utf-8",
        )  # fmt: skip

    def add(self, path: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")

    def run_tool(self, *arguments: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = tool.main(list(arguments), root=self.root)
        return code, out.getvalue()

    def lanes(self) -> dict[str, list[str]]:
        return tool.parse(self.manifest.read_text(encoding="utf-8"))

    def test_a_new_module_is_stale_then_joins_the_unit_lane(self) -> None:
        self.assertEqual(0, self.run_tool("--check")[0])
        self.add("tests/x/test_c.py")
        code, message = self.run_tool("--check")
        self.assertEqual(1, code)
        self.assertIn("tools/render_test_modules.py", message)
        self.assertEqual(0, self.run_tool()[0])
        self.assertEqual(["tests/x/test_a.py"], self.lanes()[tool.REPO])
        self.assertEqual(
            ["tests/x/test_b.py", "tests/x/test_c.py"], self.lanes()[tool.UNIT]
        )
        self.assertEqual(0, self.run_tool("--check")[0])

    def test_a_deleted_module_is_stale_then_leaves(self) -> None:
        (self.root / "tests/x/test_a.py").unlink()
        self.assertEqual(1, self.run_tool("--check")[0])
        self.assertEqual(0, self.run_tool()[0])
        self.assertEqual([], self.lanes()[tool.REPO])

    def test_a_module_in_both_lanes_is_refused(self) -> None:
        both = {
            tool.REPO: ["tests/x/test_a.py", "tests/x/test_b.py"],
            tool.UNIT: ["tests/x/test_b.py"],
        }
        self.manifest.write_text(tool.render(both), encoding="utf-8")
        code, message = self.run_tool("--check")
        self.assertEqual(2, code)
        self.assertIn("is in both variables", message)

    def test_a_manifest_without_a_lane_is_refused(self) -> None:
        self.manifest.write_text("REPO_TEST_MODULES := a\n", encoding="utf-8")
        self.assertEqual(2, self.run_tool()[0])


if __name__ == "__main__":
    unittest.main()

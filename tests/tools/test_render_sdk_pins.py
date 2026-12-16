"""In-process tests of ``tools/render_sdk_pins.py`` (M13 PIN-1).

The auditor's acceptance tests (``tests/tools/test_advance_core_action_pins.py``,
``Pin1SingleSourceSdkRevisionTests``) drive the tool as a subprocess over a
copy of the whole tree. These call it in process over a copy of only the
files it reads, and cover its failure paths: a missing or ambiguous anchor, an
unreadable manifest, a canary with no base leg, and a drift that changes the
line count.
"""

from __future__ import annotations

import io
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import render_sdk_pins as pins  # noqa: E402

NEW = "0123456789abcdef0123456789abcdef01234567"


def _inputs() -> list[Path]:
    paths = {mirror.path for mirror in pins.MIRRORS}
    paths |= {pins.MANIFEST, pins.ORG_CI, pins.SINK, pins.CANARY}
    # The sink's shadow pins are rendered from the target tree's own
    # nightly-full-suite.yml (nightly_sink.read_shadow_pins).
    paths.add(pins.nightly_sink.FULL_SUITE)
    return sorted(paths)


class TargetPinsTests(unittest.TestCase):
    """The sink is rendered with the target tree's shadow pins (Codex, #648)."""

    def test_the_targets_pins_are_kept_not_the_tools(self) -> None:
        moved = "b" * 39 + "c"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in _inputs():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / path, root / path)
            current = pins.nightly_sink.read_shadow_pins(ROOT)
            for path in (pins.nightly_sink.FULL_SUITE, pins.SINK):
                text = (root / path).read_text(encoding="utf-8")
                (root / path).write_text(
                    text.replace(current[0], moved), encoding="utf-8"
                )
            rendered = pins.expected(root)[pins.SINK]
        self.assertIn(f"L9_ASSURANCE_RELEASE: {moved}", rendered)
        self.assertNotIn(current[0], rendered)


class RenderSdkPinsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.root = Path(self._directory.name)
        for path in _inputs():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / path, target)
        self.default = pins.default_revision(self.root)

    def tearDown(self) -> None:
        self._directory.cleanup()

    def main(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = pins.main(["--root", str(self.root), *argv])
        return code, out.getvalue()

    def advance(self, revision: str) -> None:
        manifest = self.root / pins.MANIFEST
        text = manifest.read_text(encoding="utf-8")
        marker = f"  revision: {self.default}\nsupported:"
        self.assertIn(marker, text)
        manifest.write_text(
            text.replace(marker, f"  revision: {revision}\nsupported:"),
            encoding="utf-8",
        )

    def test_check_passes_on_the_shipped_mirrors(self) -> None:
        code, out = self.main("--check")
        self.assertEqual(0, code, out)
        self.assertIn(self.default, out)

    def test_render_of_a_current_tree_writes_nothing(self) -> None:
        before = {p: (self.root / p).read_bytes() for p in _inputs()}
        code, out = self.main()
        self.assertEqual(0, code, out)
        self.assertNotIn("wrote ", out)
        self.assertEqual(before, {p: (self.root / p).read_bytes() for p in _inputs()})

    def test_an_advance_renders_every_mirror_and_then_checks_clean(self) -> None:
        self.advance(NEW)
        code, out = self.main("--check")
        self.assertEqual(1, code)
        for path, line in pins.rendered_locations(self.root):
            self.assertIn(f"{path}:{line}", out)
        code, out = self.main()
        self.assertEqual(0, code, out)
        self.assertIn(f"wrote {pins.SINK.as_posix()}", out)
        self.assertIn(f"wrote {pins.CANARY.as_posix()}", out)
        for path, line in pins.rendered_locations(self.root):
            text = (self.root / path).read_text(encoding="utf-8").split("\n")
            self.assertIn(NEW, text[line - 1], f"{path}:{line}")
        self.assertEqual(0, self.main("--check")[0])

    def test_the_canary_base_leg_is_never_a_mirror(self) -> None:
        canary = (self.root / pins.CANARY).read_text(encoding="utf-8")
        base = pins._base_span(canary)
        located = [
            n - 1
            for p, n in pins.rendered_locations(self.root)
            if p == pins.CANARY.as_posix()
        ]
        self.assertTrue(located)
        self.assertFalse(set(located) & set(base))

    def test_a_missing_anchor_is_an_error(self) -> None:
        target = self.root / ".github/actions/provision-sdk/provision.py"
        text = target.read_text(encoding="utf-8")
        target.write_text(text.replace("EXPECTED_REVISION = ", "EXPECTED = "), "utf-8")
        code, out = self.main("--check")
        self.assertEqual(2, code)
        self.assertIn("provision.py: expected one line", out)

    def test_an_ambiguous_anchor_is_an_error(self) -> None:
        target = self.root / ".l9/architecture.yaml"
        text = target.read_text(encoding="utf-8")
        target.write_text(text + f"  revision: {self.default}\n", "utf-8")
        code, out = self.main()
        self.assertEqual(2, code)
        self.assertIn("found 2", out)

    def test_a_manifest_without_one_default_is_an_error(self) -> None:
        (self.root / pins.MANIFEST).write_text("schema: x\n", encoding="utf-8")
        code, out = self.main("--check")
        self.assertEqual(2, code)
        self.assertIn("exactly one git default revision", out)

    def test_an_unreadable_file_is_an_error(self) -> None:
        (self.root / pins.ORG_CI).unlink()
        code, out = self.main("--check")
        self.assertEqual(2, code)
        self.assertIn("unreadable", out)

    def test_an_unreadable_manifest_is_an_error(self) -> None:
        (self.root / pins.MANIFEST).unlink()
        code, out = self.main()
        self.assertEqual(2, code)
        self.assertIn("unreadable", out)

    def test_a_canary_without_a_base_leg_is_an_error(self) -> None:
        canary = self.root / pins.CANARY
        text = canary.read_text(encoding="utf-8")
        canary.write_text(text.replace("base pins leg: end", "base leg gone"), "utf-8")
        with self.assertRaises(pins.RenderError):
            pins.rendered_locations(self.root)

    def test_a_canary_render_error_is_reported_not_raised(self) -> None:
        def refuse(*_args: object, **_kwargs: object) -> str:
            raise pins.promotion_canary.CanaryError("no inlined block")

        with mock.patch.object(pins.promotion_canary, "render", refuse):
            code, out = self.main("--check")
        self.assertEqual(2, code)
        self.assertIn("no inlined block", out)

    def test_a_hand_edited_canary_head_is_named_by_line(self) -> None:
        canary = self.root / pins.CANARY
        [(_, line)] = [
            (p, n)
            for p, n in pins.rendered_locations(self.root)
            if p == pins.CANARY.as_posix()
        ]
        lines = canary.read_text(encoding="utf-8").split("\n")
        lines[line - 1] = lines[line - 1].replace(self.default, NEW)
        canary.write_text("\n".join(lines), encoding="utf-8")
        code, out = self.main("--check")
        self.assertEqual(1, code)
        self.assertIn(f"{pins.CANARY.as_posix()}:{line} ", out)

    def test_drift_names_each_changed_line(self) -> None:
        self.assertEqual([], pins.drift("a\nb\nc", "a\nb\nc"))
        self.assertEqual([2], pins.drift("a\nx\nc", "a\nb\nc"))
        self.assertEqual([2], pins.drift("a\nx\nc", "a\nc"))
        self.assertEqual([2, 3], pins.drift("a\nx\ny\nd", "a\nb\nd"))
        self.assertTrue(pins.drift("a\nb", "a\nb\nc"))


if __name__ == "__main__":
    unittest.main()

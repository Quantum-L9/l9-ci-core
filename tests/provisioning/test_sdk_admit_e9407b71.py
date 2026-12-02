"""Acceptance tests for SDK-ADMIT (ci-core-analyze-01).

Lane spec: docs/campaigns/ci-core-analyze-01/handoff/END_SESSION_BRIEF.md
section 5, FIRST NEXT ACTION, step 1 (at l9-ci-core 02f74d27): l9-ci-sdk main
e9407b71 is admitted to ``supported`` with the same fields as the default
7de738e9, and the default does not move (that rides with PIN-2b), so
``tools/render_sdk_pins.py --check`` stays clean.
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

import yaml

# The default is a PIN-1 rendered mirror (render_sdk_pins.py rewrites it), not
# a second hand-written copy: the manifest default stays its only source.
from tests.provisioning.test_compatibility_manifest import (
    EXPECTED_SHA as DEFAULT_SHA,
)

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".l9" / "sdk-compatibility.yaml"
RENDER = ROOT / "tools" / "render_sdk_pins.py"

ADMITTED_SHA = "e9407b71054eca7d2c1c2fdef9e63e6dbf268a02"
PRIOR_ADMITTED_SHA = "e460ae520fb4a1d96bc50a08a79e680d9ed568fc"


class SdkAdmitE9407b71Tests(unittest.TestCase):
    def _load(self) -> dict:
        return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))

    def _entry(self, data: dict, revision: str) -> dict:
        matches = [e for e in data["supported"] if e["revision"] == revision]
        self.assertEqual(len(matches), 1, f"{revision} listed {len(matches)} times")
        return matches[0]

    def test_e9407b71_is_listed_once(self) -> None:
        self._entry(self._load(), ADMITTED_SHA)

    def test_e9407b71_has_the_same_fields_as_the_default(self) -> None:
        data = self._load()
        admitted = dict(self._entry(data, ADMITTED_SHA))
        default = dict(self._entry(data, DEFAULT_SHA))
        self.assertEqual(admitted.pop("revision"), ADMITTED_SHA)
        default.pop("revision")
        self.assertEqual(admitted, default)

    def test_default_is_unchanged(self) -> None:
        data = self._load()
        self.assertEqual(data["default"]["revision"], DEFAULT_SHA)
        self.assertEqual(data["supported"][0]["revision"], DEFAULT_SHA)
        self.assertNotEqual(data["default"]["revision"], ADMITTED_SHA)

    def test_prior_admitted_entry_is_retained(self) -> None:
        self._entry(self._load(), PRIOR_ADMITTED_SHA)

    def test_admission_comment_names_the_sdk_prs(self) -> None:
        text = MANIFEST.read_text(encoding="utf-8")
        head, _, _ = text.partition(f"revision: {ADMITTED_SHA}")
        comment = head[head.rfind("  # e9407b71") :]
        self.assertTrue(comment.startswith("  # e9407b71"), "no e9407b71 comment")
        for pr in ("#150", "#152", "#153"):
            with self.subTest(pr=pr):
                self.assertIn(pr, comment)
        self.assertIn("2026-12-02", comment)

    def test_render_check_is_clean(self) -> None:
        result = subprocess.run(
            [sys.executable, str(RENDER), "--check"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()

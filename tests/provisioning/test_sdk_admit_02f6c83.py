"""CICV-A: l9-ci 2.2.0 admitted (step one: listed, not the default).

02f6c832 is the commit the l9-ci-sdk ``v2.2.0`` tag names (released
2026-12-14; the annotated tag object is 9266b31d; PyPI publish run
49220813225). Step one lists it so a workflow may provision it explicitly (the
nightly full suite's ``observation project-tests``); the default, 0ce94d7d, is
unchanged. Precedent: #555 (CIA-CORE-SDK-PIN-2.1.1 step one).
"""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

from tests.provisioning.test_compatibility_manifest import (
    EXPECTED_SHA,
    PRE_PROJECT_TESTS_SHA,
)

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".l9" / "sdk-compatibility.yaml"
RELEASE_SHA = "02f6c832fa99ea652bdf7292f24a3f946a339405"
# The default, read through the rendered mirror (PIN-1: no other copy).
DEFAULT_SHA = EXPECTED_SHA


class SdkAdmit02f6c83Tests(unittest.TestCase):
    def _load(self) -> dict:
        return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))

    def _entry(self, data: dict, revision: str) -> dict:
        matches = [e for e in data["supported"] if e["revision"] == revision]
        self.assertEqual(1, len(matches), f"{revision} listed {len(matches)} times")
        return matches[0]

    def test_release_is_listed_once_and_not_the_default(self) -> None:
        data = self._load()
        self._entry(data, RELEASE_SHA)
        self.assertEqual(DEFAULT_SHA, data["default"]["revision"])
        self.assertNotEqual(RELEASE_SHA, DEFAULT_SHA)

    def test_release_has_the_default_fields_plus_project_tests(self) -> None:
        # The default at admission (2.1.1, now the tested rollback).
        data = self._load()
        release = dict(self._entry(data, RELEASE_SHA))
        default = dict(self._entry(data, PRE_PROJECT_TESTS_SHA))
        release_paths = release.pop("required_cli_paths")
        default_paths = default.pop("required_cli_paths")
        release.pop("revision")
        default.pop("revision")
        self.assertEqual(default, release)
        self.assertEqual(default_paths + ["observation project-tests"], release_paths)

    def test_admission_comment_names_the_release(self) -> None:
        _, _, entries = MANIFEST.read_text(encoding="utf-8").partition("\nsupported:\n")
        head, _, _ = entries.partition(f"revision: {RELEASE_SHA}")
        comment = head[head.rfind("  # 02f6c832") :]
        self.assertTrue(comment.startswith("  # 02f6c832"), "no 02f6c832 comment")
        self.assertIn("v2.2.0", comment)
        self.assertIn("observation project-tests", comment)


if __name__ == "__main__":
    unittest.main()

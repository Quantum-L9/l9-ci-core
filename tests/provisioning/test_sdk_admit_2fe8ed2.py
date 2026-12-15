"""CICV-M134 step one: l9-ci 2.3.0 admitted (listed, not the default).

2fe8ed26 is the commit the l9-ci-sdk ``v2.3.0`` tag names. Step one lists it
with 02f6c832's fields; the default, 0ce94d7d, is unchanged until step two.
Precedent: test_sdk_admit_02f6c83.py (CICV-A step one).
"""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

from tests.provisioning.test_compatibility_manifest import EXPECTED_SHA

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".l9" / "sdk-compatibility.yaml"
RELEASE_SHA = "2fe8ed263658a25b4b8003624db996e865f6b20f"
PREVIOUS_SHA = "02f6c832fa99ea652bdf7292f24a3f946a339405"
# The default, read through the rendered mirror (PIN-1: no other copy).
DEFAULT_SHA = EXPECTED_SHA


class SdkAdmit2fe8ed2Tests(unittest.TestCase):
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

    def test_release_has_the_previous_releases_fields(self) -> None:
        # Same contract, requirements, runtime lock, protocols and required
        # CLI paths as 2.2.0: `manifest verify` is not added, Core calls it
        # nowhere.
        data = self._load()
        release = dict(self._entry(data, RELEASE_SHA))
        previous = dict(self._entry(data, PREVIOUS_SHA))
        release.pop("revision")
        previous.pop("revision")
        self.assertEqual(previous, release)
        self.assertNotIn("manifest verify", release["required_cli_paths"])

    def test_admission_comment_names_the_release_and_its_evidence(self) -> None:
        _, _, entries = MANIFEST.read_text(encoding="utf-8").partition("\nsupported:\n")
        head, _, _ = entries.partition(f"revision: {RELEASE_SHA}")
        comment = head[head.rfind("  # 2fe8ed26") :]
        self.assertTrue(comment.startswith("  # 2fe8ed26"), "no 2fe8ed26 comment")
        for fact in ("v2.3.0", "manifest verify", "--waivers", "96cad347", "uv.lock"):
            self.assertIn(fact, comment)


if __name__ == "__main__":
    unittest.main()

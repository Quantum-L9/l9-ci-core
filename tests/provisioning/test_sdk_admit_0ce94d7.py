"""CIA-CORE-SDK-PIN-2.1.1 step one: admit the released l9-ci 2.1.1.

0ce94d7d is the commit the l9-ci-sdk ``v2.1.1`` tag names (released
2026-12-12; the annotated tag object is 94a9eec6). It is listed with the
default's fields and the default does not move: the default advances in step
two, after the Core action pins reach this admission's merge, so the pinned
provision-sdk admits it (§43, §70).

The default is read through the rendered mirror ``EXPECTED_SHA`` (PIN-1: no
other copy of the default exists). Precedent: #549
(tests/provisioning/test_sdk_admit_2b5e8bd.py, step one).
"""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

from tests.provisioning.test_compatibility_manifest import EXPECTED_SHA

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".l9" / "sdk-compatibility.yaml"
RELEASE_SHA = "0ce94d7dff969cc0dc2c5474875ed33774ef796a"
# The release candidate it extends is the current default, so it is read through
# the rendered mirror rather than restated (PIN-1); it stays listed.
RELEASE_CANDIDATE_SHA = EXPECTED_SHA


class SdkAdmit0ce94d7Tests(unittest.TestCase):
    def _load(self) -> dict:
        return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))

    def _entry(self, data: dict, revision: str) -> dict:
        matches = [e for e in data["supported"] if e["revision"] == revision]
        self.assertEqual(len(matches), 1, f"{revision} listed {len(matches)} times")
        return matches[0]

    def test_release_is_listed_once(self) -> None:
        self._entry(self._load(), RELEASE_SHA)

    def test_release_has_the_same_fields_as_the_default(self) -> None:
        data = self._load()
        admitted = dict(self._entry(data, RELEASE_SHA))
        default = dict(self._entry(data, EXPECTED_SHA))
        self.assertEqual(admitted.pop("revision"), RELEASE_SHA)
        default.pop("revision")
        self.assertEqual(admitted, default)

    def test_default_is_unchanged_until_step_two(self) -> None:
        data = self._load()
        self.assertEqual(data["default"]["revision"], EXPECTED_SHA)
        self.assertEqual(data["supported"][0]["revision"], EXPECTED_SHA)
        self.assertNotEqual(data["default"]["revision"], RELEASE_SHA)

    def test_release_candidate_is_retained(self) -> None:
        self._entry(self._load(), RELEASE_CANDIDATE_SHA)

    def test_admission_comment_names_the_release(self) -> None:
        text = MANIFEST.read_text(encoding="utf-8")
        head, _, _ = text.partition(f"revision: {RELEASE_SHA}")
        comment = head[head.rfind("  # 0ce94d7d") :]
        self.assertTrue(comment.startswith("  # 0ce94d7d"), "no 0ce94d7d comment")
        self.assertIn("v2.1.1", comment)
        self.assertIn("CIA-CORE-SDK-PIN-2.1.1", comment)


if __name__ == "__main__":
    unittest.main()

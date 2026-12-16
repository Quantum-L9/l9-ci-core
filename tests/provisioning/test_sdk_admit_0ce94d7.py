"""CIA-CORE-SDK-PIN-2.1.1: the released l9-ci 2.1.1, admitted then default.

0ce94d7d is the commit the l9-ci-sdk ``v2.1.1`` tag names (released
2026-12-12; the annotated tag object is 94a9eec6). Step one (#555, merge
6d5e866f) listed it with the default's fields, the default unchanged. Step two
makes it the default and, in the same pull request, advances the Core action
pins to 6d5e866f, whose provision-sdk lists it (§43, §70). 342f80b5, the
default it replaces, stays listed second as the tested rollback.

The release's revision is the manifest's default, read through the rendered
mirror ``EXPECTED_SHA`` (PIN-1: no other copy of the default exists).
Precedent: #525 (tests/provisioning/test_sdk_admit_342f80b.py, step two).
"""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

from tests.provisioning.test_compatibility_manifest import EXPECTED_SHA

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".l9" / "sdk-compatibility.yaml"
# SDK-2.4.0 step two moved the default to 8d866bc0 (v2.4.0); 2.1.1 is no
# longer the default, so it is named here, not read through the rendered
# mirror, and it is the tested rollback.
RELEASE_SHA = "0ce94d7dff969cc0dc2c5474875ed33774ef796a"
# The rollback 2.1.1 step two kept; it stays listed, after 0ce94d7d.
ROLLBACK_SHA = "342f80b547eb228b394cb70464d34ac0897ec2bc"
# The prior release this one extends; it stays listed.
PRIOR_RELEASE_SHA = "2b5e8bd81ca849080450f207ce465b5f2cfb3e7b"


class SdkAdmit0ce94d7Tests(unittest.TestCase):
    def _load(self) -> dict:
        return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))

    def _entry(self, data: dict, revision: str) -> dict:
        matches = [e for e in data["supported"] if e["revision"] == revision]
        self.assertEqual(len(matches), 1, f"{revision} listed {len(matches)} times")
        return matches[0]

    def test_release_is_listed_once(self) -> None:
        self._entry(self._load(), RELEASE_SHA)

    def test_release_is_the_tested_rollback_second(self) -> None:
        data = self._load()
        self.assertNotEqual(data["default"]["revision"], RELEASE_SHA)
        self.assertEqual(data["supported"][0]["revision"], EXPECTED_SHA)
        self.assertEqual(data["supported"][1]["revision"], RELEASE_SHA)

    def test_prior_rollback_is_listed_third_with_the_same_fields(
        self,
    ) -> None:
        data = self._load()
        rollback = dict(self._entry(data, ROLLBACK_SHA))
        release = dict(self._entry(data, RELEASE_SHA))
        self.assertEqual(rollback.pop("revision"), ROLLBACK_SHA)
        release.pop("revision")
        self.assertEqual(rollback, release)
        self.assertEqual(data["supported"][2]["revision"], ROLLBACK_SHA)

    def test_prior_release_is_retained(self) -> None:
        self._entry(self._load(), PRIOR_RELEASE_SHA)

    def test_admission_comment_names_the_release(self) -> None:
        # The supported entry, not the default block, which comes first.
        _, _, entries = MANIFEST.read_text(encoding="utf-8").partition("\nsupported:\n")
        head, _, _ = entries.partition(f"revision: {RELEASE_SHA}")
        comment = head[head.rfind("  # 0ce94d7d") :]
        self.assertTrue(comment.startswith("  # 0ce94d7d"), "no 0ce94d7d comment")
        self.assertIn("v2.1.1", comment)
        self.assertIn("CIA-CORE-SDK-PIN-2.1.1", comment)
        self.assertIn("342f80b5 below is the tested rollback", comment)


if __name__ == "__main__":
    unittest.main()

"""CORE-SDK-PIN-2.1.0 step one: admit the released l9-ci 2.1.0.

2b5e8bd8 is the commit the l9-ci-sdk ``v2.1.0`` tag names (released
2026-12-11), 12 commits past the release candidate 342f80b5. It is listed with
the default's fields and the default does not move: the default advances in
step two, after the Core action pins reach this admission's merge, so the
pinned provision-sdk admits it (§43, §70).

The default is read through the rendered mirror ``EXPECTED_SHA`` (PIN-1: no
other copy of the default exists). Precedent: #499
(tests/provisioning/test_sdk_admit_342f80b.py, step one).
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
RELEASE_SHA = "2b5e8bd81ca849080450f207ce465b5f2cfb3e7b"
# The release candidate it extends is the current default, so it is read through
# the rendered mirror rather than restated (PIN-1); it stays listed.
RELEASE_CANDIDATE_SHA = EXPECTED_SHA


class SdkAdmit2b5e8bdTests(unittest.TestCase):
    def _load(self) -> dict:
        return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))

    def _entry(self, data: dict, revision: str) -> dict:
        matches = [e for e in data["supported"] if e["revision"] == revision]
        self.assertEqual(len(matches), 1, f"{revision} listed {len(matches)} times")
        return matches[0]

    def test_release_is_listed_once(self) -> None:
        self._entry(self._load(), RELEASE_SHA)

    def test_release_has_the_same_fields_as_the_default(self) -> None:
        # The default's fields at admission; since CICV-M134 step two the
        # default also carries `observation project-tests` (2.2.0), so the
        # comparison is with 2.1.1, which shares the pre-2.2.0 field set.
        data = self._load()
        admitted = dict(self._entry(data, RELEASE_SHA))
        default = dict(self._entry(data, PRE_PROJECT_TESTS_SHA))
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
        comment = head[head.rfind("  # 2b5e8bd8") :]
        self.assertTrue(comment.startswith("  # 2b5e8bd8"), "no 2b5e8bd8 comment")
        self.assertIn("v2.1.0", comment)
        self.assertIn("CORE-SDK-PIN-2.1.0", comment)


if __name__ == "__main__":
    unittest.main()

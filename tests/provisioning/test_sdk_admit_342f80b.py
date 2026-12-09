"""INT-SDK step one (CI-FR01): admit the l9-ci 2.1.0 release candidate.

342f80b5 is the SHA SDK-REL-2 (l9-ci-sdk#171) qualified and pinned for the
``v2.1.0`` tag. It is listed with the default's fields and the default does not
move: the default advances in INT-SDK step two, together with the Core action
pins, so the pinned provision-sdk admits it.

Spec: docs/campaigns/ci-fr01/lanes/INT-SDK.md. Precedent: #408
(tests/provisioning/test_compatibility_manifest.py SdkAdmitE9407b71Tests).
"""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

from tests.provisioning.test_compatibility_manifest import EXPECTED_SHA

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".l9" / "sdk-compatibility.yaml"
RELEASE_CANDIDATE_SHA = "342f80b547eb228b394cb70464d34ac0897ec2bc"
# The admitted entry it extends; it stays listed.
PRIOR_ADMITTED_SHA = "e9407b71054eca7d2c1c2fdef9e63e6dbf268a02"


class SdkAdmit342f80bTests(unittest.TestCase):
    def _load(self) -> dict:
        return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))

    def _entry(self, data: dict, revision: str) -> dict:
        matches = [e for e in data["supported"] if e["revision"] == revision]
        self.assertEqual(len(matches), 1, f"{revision} listed {len(matches)} times")
        return matches[0]

    def test_release_candidate_is_listed_once(self) -> None:
        self._entry(self._load(), RELEASE_CANDIDATE_SHA)

    def test_release_candidate_has_the_same_fields_as_the_default(self) -> None:
        data = self._load()
        admitted = dict(self._entry(data, RELEASE_CANDIDATE_SHA))
        default = dict(self._entry(data, EXPECTED_SHA))
        self.assertEqual(admitted.pop("revision"), RELEASE_CANDIDATE_SHA)
        default.pop("revision")
        self.assertEqual(admitted, default)

    def test_default_is_unchanged_until_step_two(self) -> None:
        data = self._load()
        self.assertEqual(data["default"]["revision"], EXPECTED_SHA)
        self.assertEqual(data["supported"][0]["revision"], EXPECTED_SHA)
        self.assertNotEqual(data["default"]["revision"], RELEASE_CANDIDATE_SHA)

    def test_prior_admitted_entry_is_retained(self) -> None:
        self._entry(self._load(), PRIOR_ADMITTED_SHA)

    def test_admission_comment_names_the_release(self) -> None:
        text = MANIFEST.read_text(encoding="utf-8")
        head, _, _ = text.partition(f"revision: {RELEASE_CANDIDATE_SHA}")
        comment = head[head.rfind("  # 342f80b5") :]
        self.assertTrue(comment.startswith("  # 342f80b5"), "no 342f80b5 comment")
        self.assertIn("v2.1.0", comment)
        self.assertIn("l9-ci-sdk#171", comment)


if __name__ == "__main__":
    unittest.main()

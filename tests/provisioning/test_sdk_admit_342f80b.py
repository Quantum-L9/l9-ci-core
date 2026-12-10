"""INT-SDK (CI-FR01): the l9-ci 2.1.0 release candidate, admitted then default.

342f80b5 is the SHA SDK-REL-2 (l9-ci-sdk#171) qualified and pinned for the
``v2.1.0`` tag. Step one listed it with the default's fields, the default
unchanged. Step two makes it the default: the Core action pins (ca586f3, §68)
already descend from step one's merge (2aa99691, #499), so the pinned
provision-sdk admits it. 7de738e9, the default it replaces, stays listed as the
tested rollback.

The release candidate's revision is the manifest's default, read through the
rendered mirror ``EXPECTED_SHA`` (PIN-1: no other copy of the default exists).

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
# Step two: the release candidate is the default.
RELEASE_CANDIDATE_SHA = EXPECTED_SHA
# The default step two replaces; it stays listed as the tested rollback.
ROLLBACK_SHA = "7de738e9d33193f2ca72bbd6f8de4d1b92f5011c"
# The admitted entry the release candidate extends; it stays listed.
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

    def test_release_candidate_is_the_default_and_first(self) -> None:
        data = self._load()
        self.assertTrue(RELEASE_CANDIDATE_SHA.startswith("342f80b5"))
        self.assertEqual(data["default"]["revision"], RELEASE_CANDIDATE_SHA)
        self.assertEqual(data["supported"][0]["revision"], RELEASE_CANDIDATE_SHA)

    def test_rollback_is_listed_with_the_same_fields_as_the_default(self) -> None:
        data = self._load()
        rollback = dict(self._entry(data, ROLLBACK_SHA))
        default = dict(self._entry(data, RELEASE_CANDIDATE_SHA))
        self.assertEqual(rollback.pop("revision"), ROLLBACK_SHA)
        default.pop("revision")
        self.assertEqual(rollback, default)
        self.assertEqual(data["supported"][1]["revision"], ROLLBACK_SHA)

    def test_prior_admitted_entry_is_retained(self) -> None:
        self._entry(self._load(), PRIOR_ADMITTED_SHA)

    def test_admission_comment_names_the_release(self) -> None:
        # The supported entry, not the default block, which comes first.
        _, _, entries = MANIFEST.read_text(encoding="utf-8").partition("\nsupported:\n")
        head, _, _ = entries.partition(f"revision: {RELEASE_CANDIDATE_SHA}")
        comment = head[head.rfind("  # 342f80b5") :]
        self.assertTrue(comment.startswith("  # 342f80b5"), "no 342f80b5 comment")
        self.assertIn("v2.1.0", comment)
        self.assertIn("l9-ci-sdk#171", comment)
        self.assertIn("7de738e9 below is", comment)


if __name__ == "__main__":
    unittest.main()

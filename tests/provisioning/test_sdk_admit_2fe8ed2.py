"""CICV-M134: the released l9-ci 2.3.0, admitted then default.

2fe8ed26 is the commit the l9-ci-sdk ``v2.3.0`` tag names. Step one (#619,
merge 26eefb36) listed it with 02f6c832's fields, the default unchanged. Step
two (CICV-A2) makes it the default and, in the same pull request, advances the
Core action pins to 26eefb36, whose provision-sdk lists it. 0ce94d7d, the
default it replaces, stays listed second as the tested rollback.

The release's revision is the manifest's default, read through the rendered
mirror ``EXPECTED_SHA`` (PIN-1: no other copy of the default exists).
Precedent: test_sdk_admit_0ce94d7.py (CIA-CORE-SDK-PIN-2.1.1 step two).
"""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

from tests.provisioning.test_compatibility_manifest import EXPECTED_SHA

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".l9" / "sdk-compatibility.yaml"
# Step two: the release is the default.
RELEASE_SHA = EXPECTED_SHA
# The previous release, whose fields this one carries.
PREVIOUS_SHA = "02f6c832fa99ea652bdf7292f24a3f946a339405"
# The default step two replaces; it stays listed as the tested rollback.
ROLLBACK_SHA = "0ce94d7dff969cc0dc2c5474875ed33774ef796a"


class SdkAdmit2fe8ed2Tests(unittest.TestCase):
    def _load(self) -> dict:
        return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))

    def _entry(self, data: dict, revision: str) -> dict:
        matches = [e for e in data["supported"] if e["revision"] == revision]
        self.assertEqual(1, len(matches), f"{revision} listed {len(matches)} times")
        return matches[0]

    def test_release_is_the_default_and_first(self) -> None:
        data = self._load()
        self.assertTrue(RELEASE_SHA.startswith("2fe8ed26"))
        self._entry(data, RELEASE_SHA)
        self.assertEqual(RELEASE_SHA, data["default"]["revision"])
        self.assertEqual(RELEASE_SHA, data["supported"][0]["revision"])

    def test_rollback_is_listed_second(self) -> None:
        data = self._load()
        self._entry(data, ROLLBACK_SHA)
        self.assertEqual(ROLLBACK_SHA, data["supported"][1]["revision"])

    def test_rollback_has_the_default_fields_without_project_tests(self) -> None:
        # 2.1.1 predates `observation project-tests` (2.2.0, l9-ci-sdk#191);
        # every other field is the default's, so a revert provisions it as is.
        data = self._load()
        release = dict(self._entry(data, RELEASE_SHA))
        rollback = dict(self._entry(data, ROLLBACK_SHA))
        release_paths = release.pop("required_cli_paths")
        rollback_paths = rollback.pop("required_cli_paths")
        release.pop("revision")
        rollback.pop("revision")
        self.assertEqual(rollback, release)
        self.assertEqual(rollback_paths + ["observation project-tests"], release_paths)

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
        for fact in (
            "v2.3.0",
            "manifest verify",
            "--waivers",
            "96cad347",
            "uv.lock",
            "CICV-M134 step two",
            "26eefb36",
            "0ce94d7d below is the tested",
        ):
            self.assertIn(fact, comment)


if __name__ == "__main__":
    unittest.main()

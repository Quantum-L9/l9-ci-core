"""CICV-A SDK-2.4.0: l9-ci 2.4.0 admitted (step one, #644), then the default.

8d866bc0 is the commit the l9-ci-sdk ``v2.4.0`` tag names. Its requirements.txt
moves PyYAML 6.0.3 -> 6.0.4, so unlike 2.2.0 and 2.3.0 it cannot share the
plain runtime lock: it carries its own requirements digest and the lock keyed
to it. Everything else matches 2.3.0. Step two (MC-A474 item 2) makes it the
default and first, and advances the Core action pins to #644's merge
(1ca132ba), whose provision-sdk lists it; 0ce94d7d (2.1.1), the default it
replaces, stays listed second as the tested rollback.
Precedent: test_sdk_admit_0ce94d7.py (CIA-CORE-SDK-PIN-2.1.1 step two).
"""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

from tests.provisioning.test_compatibility_manifest import EXPECTED_SHA, LOCKS

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".l9" / "sdk-compatibility.yaml"
# Step two: the release is the default, read through the rendered mirror
# (PIN-1: no other copy of the default exists).
RELEASE_SHA = EXPECTED_SHA
# The SDK commit that introduced these requirements (#188, PyYAML 6.0.4); the
# lock is derived from it, so its header names no copy of the default.
LOCK_SOURCE_SHA = "8e25ffc322f4169cff7d270a829347c429254f24"
PREVIOUS_SHA = "2fe8ed263658a25b4b8003624db996e865f6b20f"
RELEASE_REQUIREMENTS = (
    "9f172397f3dbd5ea118c30cd735cf20769d369f5ae64ec3c97cf40ebe78b41d4"
)
RELEASE_LOCK = "cpython-3.12.14-linux-x86_64-9f172397f3db.txt"
PLAIN_LOCK = "cpython-3.12.14-linux-x86_64.txt"
# The default, read through the rendered mirror (PIN-1: no other copy).
DEFAULT_SHA = EXPECTED_SHA
# The default step two replaces (2.1.1); it stays listed as the tested rollback.
ROLLBACK_SHA = "0ce94d7dff969cc0dc2c5474875ed33774ef796a"


class SdkAdmit8d866bcTests(unittest.TestCase):
    def _load(self) -> dict:
        return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))

    def _entry(self, data: dict, revision: str) -> dict:
        matches = [e for e in data["supported"] if e["revision"] == revision]
        self.assertEqual(1, len(matches), f"{revision} listed {len(matches)} times")
        return matches[0]

    def test_release_is_listed_once_and_is_the_default_and_first(self) -> None:
        data = self._load()
        self._entry(data, RELEASE_SHA)
        self.assertTrue(RELEASE_SHA.startswith("8d866bc0"))
        self.assertEqual(RELEASE_SHA, data["default"]["revision"])
        self.assertEqual(RELEASE_SHA, data["supported"][0]["revision"])
        self.assertEqual(ROLLBACK_SHA, data["supported"][1]["revision"])

    def test_release_differs_from_2_3_0_only_in_requirements_and_lock(self) -> None:
        data = self._load()
        release = dict(self._entry(data, RELEASE_SHA))
        previous = dict(self._entry(data, PREVIOUS_SHA))
        self.assertEqual(RELEASE_REQUIREMENTS, release["requirements_sha256"])
        self.assertEqual([RELEASE_LOCK], release["runtime_locks"])
        self.assertEqual([PLAIN_LOCK], previous["runtime_locks"])
        for field in ("revision", "requirements_sha256", "runtime_locks"):
            release.pop(field)
            previous.pop(field)
        self.assertEqual(previous, release)

    def test_release_lock_closes_its_requirements_with_pyyaml_6_0_4(self) -> None:
        text = (LOCKS / RELEASE_LOCK).read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertIn(
            f"# Derived by lock_runtime.py from SDK {LOCK_SOURCE_SHA} requirements.txt",
            lines,
        )
        self.assertIn("pyyaml==6.0.4 \\", lines)
        # Locked under CPython 3.12, so referencing's
        # `typing-extensions; python_version < "3.13"` is in the closure.
        self.assertIn("typing-extensions==4.16.0 \\", lines)
        plain = (LOCKS / PLAIN_LOCK).read_text(encoding="utf-8").splitlines()
        self.assertIn("pyyaml==6.0.3 \\", plain)

    def test_admission_comment_names_the_release_and_its_evidence(self) -> None:
        _, _, entries = MANIFEST.read_text(encoding="utf-8").partition("\nsupported:\n")
        head, _, _ = entries.partition(f"revision: {RELEASE_SHA}")
        comment = head[head.rfind("  # 8d866bc0") :]
        self.assertTrue(comment.startswith("  # 8d866bc0"), "no 8d866bc0 comment")
        for fact in (
            "v2.4.0",
            "810e9b01",
            "PyYAML 6.0.3 -> 6.0.4",
            "9f172397",
            "--help",
            "0ce94d7d below is the tested rollback",
        ):
            self.assertIn(fact, comment)


class SdkAdmit471942eTests(unittest.TestCase):
    """CI-SELECTIVE-REUSE-01 P2 L-J: l9-ci 2.5.0 listed, not the default, with
    2.4.0's fields: its requirements.txt is byte-identical."""

    RELEASE = "471942ee0d8bb9b6119efda833d0e52c12e5a186"

    def test_it_is_listed_once_with_the_defaults_fields(self) -> None:
        text = MANIFEST.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
        self.assertNotEqual(self.RELEASE, data["default"]["revision"])
        by_revision = {e["revision"]: dict(e) for e in data["supported"]}
        self.assertEqual(len(data["supported"]), len(by_revision))
        release, default = by_revision[self.RELEASE], by_revision[DEFAULT_SHA]
        release.pop("revision")
        default.pop("revision")
        self.assertEqual(default, release)
        head, _, _ = text.partition(f"revision: {self.RELEASE}")
        comment = head[head.rfind("  # 471942ee") :]
        for fact in ("v2.5.0", "9f172397", "evaluated_rules", "--help"):
            self.assertIn(fact, comment)


class SdkAdmit156bacbTests(unittest.TestCase):
    """l9-ci 2.6.0 listed, not the default, with 2.5.0's fields: its
    requirements.txt is byte-identical."""

    RELEASE = "156bacba6e521f926e57d30711697764423f2318"

    def test_it_is_listed_once_with_2_5_0s_fields(self) -> None:
        text = MANIFEST.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
        self.assertNotEqual(self.RELEASE, data["default"]["revision"])
        by_revision = {e["revision"]: dict(e) for e in data["supported"]}
        self.assertEqual(len(data["supported"]), len(by_revision))
        release = by_revision[self.RELEASE]
        previous = by_revision[SdkAdmit471942eTests.RELEASE]
        release.pop("revision")
        previous.pop("revision")
        self.assertEqual(previous, release)
        head, _, _ = text.partition(f"revision: {self.RELEASE}")
        comment = head[head.rfind("  # 156bacba") :]
        for fact in ("v2.6.0", "9f172397", "project-leg", "--help"):
            self.assertIn(fact, comment)


if __name__ == "__main__":
    unittest.main()

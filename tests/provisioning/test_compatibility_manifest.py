from __future__ import annotations
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / ".l9" / "sdk-compatibility.yaml"
LOCKS = ROOT / ".github" / "actions" / "provision-sdk" / "locks"
# l9-ci-sdk at the promoted revision: 7de738e9, the L8a merge (l9-ci-sdk#149),
# promoted by ci-core-analyze-01 L9a (2026-12-01).
EXPECTED_SHA = "8d866bc06cb70da23cb52f30c1da92cafdda0216"
# Retained as a tested rollback (the prior default).
ROLLBACK_SHA = "4a887396990a59ffb4a7108790b2fa1005c7865d"
# Removed: two generations behind the released contract; lacks the
# `semgrep run` + `gate evaluate` handoff, so no longer an active rollback.
REMOVED_SHA = "0779fca8238011f8abea551895f96584676e9d17"
# SDK-ADMIT (ci-core-analyze-01, 2026-12-02): l9-ci-sdk main e9407b71 is listed,
# not the default. Spec: docs/campaigns/ci-core-analyze-01/handoff/
# END_SESSION_BRIEF.md section 5, FIRST NEXT ACTION, step 1 (at 02f74d27).
ADMITTED_SHA = "e9407b71054eca7d2c1c2fdef9e63e6dbf268a02"
PRIOR_ADMITTED_SHA = "e460ae520fb4a1d96bc50a08a79e680d9ed568fc"
RENDER = ROOT / "tools" / "render_sdk_pins.py"
# l9-ci 2.1.1 (0ce94d7d): the default until SDK-2.4.0 step two, now the tested
# rollback. Entries admitted "with the default's fields" before 2.4.0 share its
# fields, so they are compared with it by name; 2.4.0 differs in requirements
# (PyYAML 6.0.4) and runtime lock.
SDK_2_1_1_SHA = "0ce94d7dff969cc0dc2c5474875ed33774ef796a"


class CompatibilityManifestTests(unittest.TestCase):
    def _load(self) -> dict:
        return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))

    def test_manifest_locks_the_sdk_revision(self) -> None:
        text = MANIFEST.read_text(encoding="utf-8")
        self.assertIn("schema: l9.sdk-compatibility/v1", text)
        self.assertIn(f"revision: {EXPECTED_SHA}", text)
        self.assertIn("l9.integration-contract/v1", text)

    def test_default_revision_is_the_promoted_sdk(self) -> None:
        data = self._load()
        self.assertEqual(data["default"]["revision"], EXPECTED_SHA)

    def test_promoted_sdk_is_first_supported_entry(self) -> None:
        data = self._load()
        revisions = [entry["revision"] for entry in data["supported"]]
        self.assertEqual(revisions[0], EXPECTED_SHA)
        # The prior default is retained as a tested rollback.
        self.assertIn(ROLLBACK_SHA, revisions)

    def test_two_generations_behind_rollback_is_removed(self) -> None:
        text = MANIFEST.read_text(encoding="utf-8")
        self.assertNotIn(REMOVED_SHA, text)

    def test_promoted_entry_declares_the_full_cli_surface(self) -> None:
        data = self._load()
        entry = next(
            item for item in data["supported"] if item["revision"] == EXPECTED_SHA
        )
        for path in (
            "providers detect",
            "semgrep run",
            "gate evaluate",
            "bundle validate",
            "bundle project-sarif",
        ):
            with self.subTest(path=path):
                self.assertIn(path, entry["required_cli_paths"])

    def test_manifest_disables_drift_mechanisms(self) -> None:
        text = MANIFEST.read_text(encoding="utf-8")
        required = (
            "arbitrary_install_commands_allowed: false",
            "dependency_manifest_install_allowed: false",
            "checkout_requirements_digest_required: true",
            "core_runtime_lock_required: true",
            "wheel_only_runtime_allowed: true",
            "floating_git_references_allowed: false",
            "short_git_revisions_allowed: false",
            "branches_allowed: false",
            "tags_allowed: false",
            "unlisted_revisions_allowed: false",
            "fallback_to_parent_allowed: false",
            "fallback_to_legacy_cli_allowed: false",
        )
        for statement in required:
            with self.subTest(statement=statement):
                self.assertIn(statement, text)

    def test_every_revision_binds_requirements_bytes_and_a_shipped_lock(self) -> None:
        data = self._load()
        for entry in data["supported"]:
            with self.subTest(revision=entry["revision"]):
                digest = entry["requirements_sha256"]
                self.assertRegex(digest, r"^[0-9a-f]{64}$")
                # One lock for the one runtime platform, plain or keyed to
                # the requirements digest it closes (provision-sdk's
                # select_runtime_lock), and it records exactly that digest.
                self.assertEqual(len(entry["runtime_locks"]), 1)
                (name,) = entry["runtime_locks"]
                self.assertIn(
                    name,
                    (
                        "cpython-3.12.14-linux-x86_64.txt",
                        f"cpython-3.12.14-linux-x86_64-{digest[:12]}.txt",
                    ),
                )
                lock = LOCKS / name
                self.assertTrue(lock.is_file())
                self.assertIn(
                    f"# (sha256:{digest}) for CPython 3.12.14 on Linux x86_64.",
                    lock.read_text(encoding="utf-8").splitlines(),
                )


class SdkAdmitE9407b71Tests(unittest.TestCase):
    """e9407b71 is admitted with the default's fields; the default does not move.

    The default is read from EXPECTED_SHA, the PIN-1 rendered mirror above, so
    a default advance stays one manifest edit plus one render.
    """

    def _load(self) -> dict:
        return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))

    def _entry(self, data: dict, revision: str) -> dict:
        matches = [e for e in data["supported"] if e["revision"] == revision]
        self.assertEqual(len(matches), 1, f"{revision} listed {len(matches)} times")
        return matches[0]

    def test_e9407b71_is_listed_once(self) -> None:
        self._entry(self._load(), ADMITTED_SHA)

    def test_e9407b71_has_the_same_fields_as_2_1_1(self) -> None:
        data = self._load()
        admitted = dict(self._entry(data, ADMITTED_SHA))
        default = dict(self._entry(data, SDK_2_1_1_SHA))
        self.assertEqual(admitted.pop("revision"), ADMITTED_SHA)
        default.pop("revision")
        self.assertEqual(admitted, default)

    def test_default_is_unchanged(self) -> None:
        data = self._load()
        self.assertEqual(data["default"]["revision"], EXPECTED_SHA)
        self.assertEqual(data["supported"][0]["revision"], EXPECTED_SHA)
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

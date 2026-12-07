"""Integrity locks for release binaries (``install-consumer-ci/locks/*.json``).

Core is the canonical owner of the shared toolchain pins; a consumer (for
example Cursor-Governance's container image) reads
``locks/<tool>-<version>.json`` beside actionlint's and installs the named
release asset only if its SHA-256 equals the lock's. A consumer refuses an
absent lock rather than defaulting, so every lock Core ships must be complete.
A tool that has a ``toolchain-lock.json`` key is locked at exactly that
version. gh has no key (AGENTS.md §26: Core locks only a tool it runs or
stamps; an operator decision on gh is pending), so its single lock file is the
version source: such a tool ships exactly one lock.

The shape is ``l9.binary-lock/v1`` exactly as actionlint's lock carries it:
``schema``, ``version``, ``release`` (the upstream release tag page) and
``platforms`` (``linux-x64`` required, ``linux-arm64`` optional), each platform
naming its release ``asset`` and that asset's ``sha256``. The download URL of
an asset is ``<release with /tag/ replaced by /download/>/<asset>``.

Campaign pec-hardening-2026-12, lane CORE-PINS
(``docs/campaigns/pec-hardening-2026-12/lanes/CORE-PINS.md``).
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
CONSUMER_CI = ROOT / ".github" / "actions" / "install-consumer-ci"
LOCKS = CONSUMER_CI / "locks"
TOOLCHAIN_LOCK = CONSUMER_CI / "toolchain-lock.json"

SCHEMA = "l9.binary-lock/v1"
REQUIRED_PLATFORMS = frozenset({"linux-x64"})
KNOWN_PLATFORMS = frozenset({"linux-x64", "linux-arm64"})
SHA256 = re.compile(r"^[0-9a-f]{64}$")
RELEASE = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/releases/tag/v(?P<version>[^/\s]+)$"
)
ASSET = re.compile(r"^[A-Za-z0-9._-]+$")

#: Tools whose consumers install a release binary from a lock beside
#: actionlint's (CORE-PINS adds gh and gitleaks). Each must have both Linux
#: platforms pinned.
BOTH_PLATFORMS = ("gh", "gitleaks")


def lock_problems(document: Any, tool: str, version: str) -> list[str]:
    """Every way ``document`` fails to be ``locks/<tool>-<version>.json``.

    An empty list is the only accepting result; a missing or malformed field
    is a problem, never a default.
    """

    if not isinstance(document, dict):
        return ["lock is not a JSON object"]
    problems: list[str] = []
    expected_keys = {"platforms", "release", "schema", "version"}
    if set(document) != expected_keys:
        problems.append(
            f"keys {sorted(document)} are not exactly {sorted(expected_keys)}"
        )
    if document.get("schema") != SCHEMA:
        problems.append(f"schema is not {SCHEMA}")
    if document.get("version") != version:
        problems.append(f"version is not {version}")
    release = document.get("release")
    match = RELEASE.match(release) if isinstance(release, str) else None
    if match is None:
        problems.append("release is not a GitHub release tag URL")
    elif match.group("version") != version:
        problems.append(f"release tag is not v{version}")
    platforms = document.get("platforms")
    if not isinstance(platforms, dict) or not platforms:
        return [*problems, "platforms is missing or empty"]
    missing = REQUIRED_PLATFORMS - set(platforms)
    if missing:
        problems.append(f"required platforms missing: {sorted(missing)}")
    unknown = set(platforms) - KNOWN_PLATFORMS
    if unknown:
        problems.append(f"unknown platforms: {sorted(unknown)}")
    for platform, entry in platforms.items():
        if not isinstance(entry, dict) or set(entry) != {"asset", "sha256"}:
            problems.append(f"{platform}: entry is not exactly asset and sha256")
            continue
        asset, digest = entry["asset"], entry["sha256"]
        if not isinstance(asset, str) or not ASSET.match(asset) or version not in asset:
            problems.append(f"{platform}: asset {asset!r} is not a versioned file name")
        if not isinstance(digest, str) or not SHA256.match(digest):
            problems.append(f"{platform}: sha256 is not 64 lowercase hex digits")
    return problems


def asset_url(document: dict[str, Any], platform: str) -> str:
    release: str = document["release"]
    asset: str = document["platforms"][platform]["asset"]
    return release.replace("/releases/tag/", "/releases/download/", 1) + "/" + asset


def asset_matches(document: dict[str, Any], platform: str, payload: Path) -> bool:
    """The consumer's acceptance rule: the downloaded bytes hash to the lock."""

    actual = hashlib.sha256(payload.read_bytes()).hexdigest()
    return actual == document["platforms"][platform]["sha256"]


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _lock_of(tool: str) -> Path:
    """The single shipped lock for ``tool`` (exact file-name prefix match)."""

    locks = [
        p for p in LOCKS.glob(f"{tool}-*.json") if p.stem.rpartition("-")[0] == tool
    ]
    if len(locks) != 1:
        raise AssertionError(f"expected one lock for {tool}, found {locks}")
    return locks[0]


class ShippedLockTests(unittest.TestCase):
    def test_every_shipped_lock_is_valid_and_names_its_file(self) -> None:
        locks = sorted(LOCKS.glob("*.json"))
        self.assertTrue(locks)
        for lock in locks:
            with self.subTest(lock=lock.name):
                tool, _, version = lock.stem.rpartition("-")
                self.assertTrue(tool)
                self.assertEqual([], lock_problems(_load(lock), tool, version))

    def test_every_shipped_lock_is_the_toolchain_lock_version(self) -> None:
        pins = _load(TOOLCHAIN_LOCK)
        versions: dict[str, list[str]] = {}
        for lock in sorted(LOCKS.glob("*.json")):
            tool, _, version = lock.stem.rpartition("-")
            versions.setdefault(tool, []).append(version)
        for tool, found in versions.items():
            with self.subTest(tool=tool):
                if tool in pins:
                    self.assertIn(pins[tool], found)
                else:
                    # No lock key: the lock file is the only version source,
                    # so it must be unambiguous.
                    self.assertEqual(1, len(found), found)

    def test_gh_and_gitleaks_have_both_linux_platforms_locked(self) -> None:
        for tool in BOTH_PLATFORMS:
            with self.subTest(tool=tool):
                lock = _lock_of(tool)
                self.assertEqual(KNOWN_PLATFORMS, set(_load(lock)["platforms"]))

    def test_gitleaks_lock_is_the_toolchain_lock_version(self) -> None:
        version = _load(TOOLCHAIN_LOCK)["gitleaks"]
        self.assertEqual(LOCKS / f"gitleaks-{version}.json", _lock_of("gitleaks"))

    def test_shipped_locks_are_canonically_formatted(self) -> None:
        for lock in sorted(LOCKS.glob("*.json")):
            with self.subTest(lock=lock.name):
                text = lock.read_text(encoding="utf-8")
                canonical = json.dumps(json.loads(text), indent=2, sort_keys=True)
                self.assertEqual(canonical + "\n", text)

    def test_asset_urls_are_release_downloads(self) -> None:
        document = _load(_lock_of("gh"))
        version = document["version"]
        self.assertEqual(
            f"https://github.com/cli/cli/releases/download/v{version}/"
            f"gh_{version}_linux_arm64.tar.gz",
            asset_url(document, "linux-arm64"),
        )


class RefusalTests(unittest.TestCase):
    """A lock that is wrong in any field is refused, never defaulted."""

    def setUp(self) -> None:
        self.version = _load(TOOLCHAIN_LOCK)["gitleaks"]
        self.valid = _load(LOCKS / f"gitleaks-{self.version}.json")
        self.assertEqual([], lock_problems(self.valid, "gitleaks", self.version))

    def _refused(self, document: Any) -> None:
        self.assertNotEqual([], lock_problems(document, "gitleaks", self.version))

    def test_each_missing_top_level_field_is_refused(self) -> None:
        for field in ("platforms", "release", "schema", "version"):
            with self.subTest(field=field):
                document = copy.deepcopy(self.valid)
                del document[field]
                self._refused(document)

    def test_each_missing_platform_field_is_refused(self) -> None:
        for field in ("asset", "sha256"):
            with self.subTest(field=field):
                document = copy.deepcopy(self.valid)
                del document["platforms"]["linux-x64"][field]
                self._refused(document)

    def test_missing_required_platform_is_refused(self) -> None:
        document = copy.deepcopy(self.valid)
        del document["platforms"]["linux-x64"]
        self._refused(document)

    def test_malformed_checksums_are_refused(self) -> None:
        digest = self.valid["platforms"]["linux-x64"]["sha256"]
        for bad in (digest[:-1], digest + "0", digest.upper(), "g" * 64, "", 0):
            with self.subTest(bad=bad):
                document = copy.deepcopy(self.valid)
                document["platforms"]["linux-x64"]["sha256"] = bad
                self._refused(document)

    def test_wrong_schema_version_or_release_is_refused(self) -> None:
        for field, bad in (
            ("schema", "l9.biome-binary-lock/v1"),
            ("version", "0.0.0"),
            ("release", "https://github.com/gitleaks/gitleaks/releases/tag/v0.0.0"),
            ("release", "https://example.invalid/gitleaks"),
        ):
            with self.subTest(field=field, bad=bad):
                document = copy.deepcopy(self.valid)
                document[field] = bad
                self._refused(document)

    def test_unknown_fields_and_platforms_are_refused(self) -> None:
        document = copy.deepcopy(self.valid)
        document["url"] = "https://example.invalid"
        self._refused(document)
        document = copy.deepcopy(self.valid)
        document["platforms"]["darwin-arm64"] = document["platforms"]["linux-x64"]
        self._refused(document)

    def test_a_wrong_checksum_refuses_the_downloaded_asset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = Path(tmp, "asset.tar.gz")
            payload.write_bytes(b"release bytes")
            document = copy.deepcopy(self.valid)
            document["platforms"]["linux-x64"]["sha256"] = hashlib.sha256(
                b"release bytes"
            ).hexdigest()
            self.assertEqual([], lock_problems(document, "gitleaks", self.version))
            self.assertTrue(asset_matches(document, "linux-x64", payload))
            # Well-formed but wrong: the shipped digest is not these bytes'.
            self.assertFalse(asset_matches(self.valid, "linux-x64", payload))


if __name__ == "__main__":
    unittest.main()

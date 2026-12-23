"""Vulnerability scan of the built image before it is published.

Pure helpers for the container-release scan steps. The action does the I/O
(build, docker save, grype, registry reads); this module validates what it is
handed and decides:

* ``grype-image``: the grype image reference Core's toolchain lock selects.
* ``db-check``: the grype database listing is well-formed and fresh.
* ``ignores``: the consumer's ignore file is valid and unexpired, rendered as a
  grype config.
* ``evaluate``: counts findings, writes the step summary, and fails at the
  configured threshold.
* ``archive-config``: the config digest of the image that was scanned.
* ``manifest-config``: the config digest of the image that was pushed.
* ``compare``: the two are the same image, or the release stops.

Standard library only, on the runner's system python3, except ``ignores``,
which reads the YAML ignore file with PyYAML at Core's pin in a venv of its own.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tarfile
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

IGNORE_SCHEMA = "l9.image-scan-ignore/v1"
#: Longest an ignore entry may run before it must be renewed or fixed.
MAX_IGNORE_DAYS = 90
#: Oldest vulnerability database the scan will judge with.
MAX_DB_AGE = timedelta(days=5)
#: The only thresholds the action accepts. ``none`` reports and never fails.
FAIL_ON = ("none", "critical")
SEVERITIES = ("Critical", "High", "Medium", "Low", "Negligible", "Unknown")

_DIGEST = re.compile(r"^sha256:[a-f0-9]{64}$")
_VULN_ID = re.compile(r"^(CVE-\d{4}-\d{4,}|GHSA(-[23456789cfghjmpqrvwx]{4}){3})$")
_DB_PATH = re.compile(r"^vulnerability-db_v6\.[\d.]+_[\dTZ:-]+_\d+\.tar\.zst$")
_ENTRY_KEYS = {"id", "package", "reason", "expires"}
_AMD64 = {"architecture": "amd64", "os": "linux"}
_ROOT_VARS = ("GITHUB_WORKSPACE", "RUNNER_TEMP")


class ScanError(ValueError):
    """Input the scan cannot judge; the step fails closed."""


def _allowed_roots() -> list[str]:
    """Directories the CLI may read and write: the job workspace, the runner
    temp dir, and the current directory. Nothing else on the runner."""
    roots = [os.getcwd()]
    roots += [os.environ[n] for n in _ROOT_VARS if os.environ.get(n)]
    return [os.path.realpath(root) for root in roots]


def confined(value: str) -> Path:
    """Resolve a CLI path (symlinks and ``..`` included) and refuse it unless
    it lies under an allowed root."""
    real = os.path.realpath(value)
    for root in _allowed_roots():
        if os.path.commonpath([root, real]) == root:
            return Path(real)
    raise ScanError(f"{value}: outside the workspace and runner temp directories")


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ScanError(f"{path}: unreadable JSON ({exc})") from exc


def _load_yaml(path: Path) -> Any:
    # PyYAML is imported only here: the ignores command runs in the action's
    # own venv with Core's PyYAML pin; every other command is stdlib only.
    import yaml

    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ScanError(f"{path}: unreadable YAML ({exc})") from exc


def _parse_time(value: object, what: str) -> datetime:
    if not isinstance(value, str):
        raise ScanError(f"{what} is not a timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ScanError(f"{what} {value!r} is not an ISO timestamp") from exc
    if parsed.tzinfo is None:
        raise ScanError(f"{what} {value!r} carries no timezone")
    return parsed


def check_db_listing(listing: object, now: datetime) -> dict[str, str]:
    """Validate grype's ``latest.json``; return the archive path and checksum."""
    if not isinstance(listing, dict):
        raise ScanError("database listing is not an object")
    if listing.get("status") != "active":
        raise ScanError(f"database listing status is {listing.get('status')!r}")
    path = listing.get("path")
    if not isinstance(path, str) or not _DB_PATH.match(path):
        raise ScanError(f"database path {path!r} is not a v6 archive name")
    checksum = listing.get("checksum")
    if not isinstance(checksum, str) or not _DIGEST.match(checksum):
        raise ScanError(f"database checksum {checksum!r} is not sha256:<64 hex>")
    built = _parse_time(listing.get("built"), "database built time")
    age = now - built
    if age > MAX_DB_AGE:
        raise ScanError(
            f"database built {built.isoformat()} is older than {MAX_DB_AGE}"
        )
    if age < -timedelta(hours=1):
        raise ScanError(f"database built {built.isoformat()} is in the future")
    return {"path": path, "checksum": checksum, "built": built.isoformat()}


def _validate_entry(raw: object, where: str, today: date) -> dict[str, str]:
    """One ignore entry: exactly four non-empty strings, a CVE/GHSA id, and an
    expiry from today to ``MAX_IGNORE_DAYS`` ahead."""
    if not isinstance(raw, dict) or set(raw) != _ENTRY_KEYS:
        raise ScanError(f"{where} must have exactly {sorted(_ENTRY_KEYS)}")
    entry = dict(raw)
    # YAML reads an unquoted 2027-01-31 as a date; a timestamp stays wrong.
    if type(entry["expires"]) is date:
        entry["expires"] = entry["expires"].isoformat()
    if not all(isinstance(v, str) and v.strip() for v in entry.values()):
        raise ScanError(f"{where}: every field is a non-empty string")
    if not _VULN_ID.match(entry["id"]):
        raise ScanError(f"{where}: id {entry['id']!r} is not a CVE or GHSA id")
    try:
        expires = date.fromisoformat(entry["expires"])
    except ValueError as exc:
        raise ScanError(
            f"{where}: expires {entry['expires']!r} is not YYYY-MM-DD"
        ) from exc
    latest = today + timedelta(days=MAX_IGNORE_DAYS)
    if expires < today:
        raise ScanError(f"{where}: {entry['id']} expired on {expires}")
    if expires > latest:
        raise ScanError(
            f"{where}: {entry['id']} expires {expires}, past the "
            f"{MAX_IGNORE_DAYS}-day limit ({latest})"
        )
    return entry


def load_ignores(path: Path, today: date) -> list[dict[str, str]]:
    """Validate the consumer ignore file. A missing file means no ignores.

    Every entry names one vulnerability in one package, says why, and expires
    within ``MAX_IGNORE_DAYS``. An expired, malformed or over-long entry fails
    the scan rather than being dropped: a silent drop would turn an ignore
    into a surprise block, and a silent keep into a permanent waiver.
    """
    if not path.exists():
        return []
    document = _load_yaml(path)
    if not isinstance(document, dict) or document.get("schema") != IGNORE_SCHEMA:
        raise ScanError(f"{path}: schema must be {IGNORE_SCHEMA}")
    if set(document) - {"schema", "ignores"}:
        raise ScanError(
            f"{path}: unknown keys {sorted(set(document) - {'schema', 'ignores'})}"
        )
    entries = document.get("ignores")
    if not isinstance(entries, list):
        raise ScanError(f"{path}: ignores must be a list")
    seen: set[tuple[str, str]] = set()
    result: list[dict[str, str]] = []
    for index, raw in enumerate(entries):
        where = f"{path}: ignores[{index}]"
        entry = _validate_entry(raw, where, today)
        key = (entry["id"], entry["package"])
        if key in seen:
            raise ScanError(f"{where}: duplicate entry for {key}")
        seen.add(key)
        result.append(entry)
    return result


def grype_config(ignores: list[dict[str, str]]) -> dict[str, Any]:
    """Render ignores as a grype config (JSON is valid YAML)."""
    return {
        "ignore": [
            {"vulnerability": entry["id"], "package": {"name": entry["package"]}}
            for entry in ignores
        ]
    }


def _severity(match: dict[str, Any]) -> str:
    value = match.get("vulnerability", {}).get("severity")
    return value if value in SEVERITIES else "Unknown"


def _fixable(match: dict[str, Any]) -> bool:
    return match.get("vulnerability", {}).get("fix", {}).get("state") == "fixed"


def evaluate(report: object, fail_on: str) -> dict[str, Any]:
    """Count a grype JSON report and decide the verdict at ``fail_on``.

    ``critical`` fails on Critical findings with a fix available; ``none``
    reports and never fails. Findings without a fix are counted, not gated:
    nothing the consumer can do clears them.
    """
    if fail_on not in FAIL_ON:
        raise ScanError(f"vulnerability-fail-on {fail_on!r} is not one of {FAIL_ON}")
    if not isinstance(report, dict) or not isinstance(report.get("matches"), list):
        raise ScanError("grype report has no matches list")
    if not isinstance(report.get("source"), dict):
        raise ScanError("grype report names no scanned source")
    matches = report["matches"]
    ignored = report.get("ignoredMatches") or []
    every = Counter(_severity(m) for m in matches)
    fixable = Counter(_severity(m) for m in matches if _fixable(m))
    blocking = sorted(
        {
            (
                m["vulnerability"].get("id", "?"),
                m.get("artifact", {}).get("name", "?"),
                m.get("artifact", {}).get("version", "?"),
                ",".join(m["vulnerability"].get("fix", {}).get("versions") or []),
            )
            for m in matches
            if fail_on == "critical" and _severity(m) == "Critical" and _fixable(m)
        }
    )
    return {
        "fail_on": fail_on,
        "all": {s: every.get(s, 0) for s in SEVERITIES},
        "fixable": {s: fixable.get(s, 0) for s in SEVERITIES},
        "ignored": len(ignored),
        "blocking": [
            {"id": i, "package": p, "version": v, "fixed_in": f}
            for i, p, v, f in blocking
        ],
        "status": "fail" if blocking else "pass",
    }


def summary_markdown(verdict: dict[str, Any], image: str, db_built: str) -> str:
    lines = [
        "### Container image vulnerability scan",
        f"- image: `{image}`",
        f"- database built: `{db_built}`",
        f"- threshold: `{verdict['fail_on']}`"
        + (" (report only)" if verdict["fail_on"] == "none" else " (fixable only)"),
        f"- ignored by `.l9` ignore file: {verdict['ignored']}",
        f"- verdict: **{verdict['status']}**",
        "",
        "| Severity | Findings | Fix available |",
        "|---|---|---|",
    ]
    lines += [
        f"| {s} | {verdict['all'][s]} | {verdict['fixable'][s]} |" for s in SEVERITIES
    ]
    if verdict["blocking"]:
        lines += ["", "Blocking findings:", ""]
        lines += [
            f"- `{b['id']}` in `{b['package']}` {b['version']} (fixed in {b['fixed_in'] or '?'})"
            for b in verdict["blocking"]
        ]
    return "\n".join(lines) + "\n"


def archive_config_digest(archive: Path) -> str:
    """Config digest of the image in a ``docker save`` archive."""
    try:
        with tarfile.open(archive) as tar:
            member = tar.extractfile("manifest.json")
            if member is None:
                raise ScanError(f"{archive}: manifest.json is not a file")
            manifest = json.loads(member.read().decode("utf-8"))
    except (OSError, KeyError, tarfile.TarError, json.JSONDecodeError) as exc:
        raise ScanError(f"{archive}: no readable manifest.json ({exc})") from exc
    if not isinstance(manifest, list) or len(manifest) != 1:
        raise ScanError(
            f"{archive}: expected exactly one image, found {manifest!r:.80}"
        )
    config = manifest[0].get("Config", "")
    match = re.fullmatch(r"(?:blobs/sha256/)?([a-f0-9]{64})(?:\.json)?", config)
    if not match:
        raise ScanError(f"{archive}: config path {config!r} carries no sha256")
    return "sha256:" + match.group(1)


def select_platform_manifest(document: object) -> str | None:
    """From a raw index, the linux/amd64 image manifest digest.

    Returns None when ``document`` is already an image manifest. Attestation
    manifests (platform unknown/unknown) are never selected.
    """
    if not isinstance(document, dict):
        raise ScanError("registry document is not an object")
    if "config" in document:
        return None
    manifests = document.get("manifests")
    if not isinstance(manifests, list):
        raise ScanError("registry document is neither an index nor a manifest")
    found = [
        m["digest"]
        for m in manifests
        if isinstance(m, dict)
        and {k: (m.get("platform") or {}).get(k) for k in _AMD64} == _AMD64
        and isinstance(m.get("digest"), str)
    ]
    if len(found) != 1:
        raise ScanError(f"index holds {len(found)} linux/amd64 manifests, expected 1")
    if not _DIGEST.match(found[0]):
        raise ScanError(f"manifest digest {found[0]!r} is not sha256")
    return found[0]


def manifest_config_digest(document: object) -> str:
    if not isinstance(document, dict) or not isinstance(document.get("config"), dict):
        raise ScanError("image manifest has no config descriptor")
    digest = document["config"].get("digest")
    if not isinstance(digest, str) or not _DIGEST.match(digest):
        raise ScanError(f"config digest {digest!r} is not sha256")
    return digest


def compare(scanned: str, shipped: str) -> None:
    for name, value in (("scanned", scanned), ("shipped", shipped)):
        if not _DIGEST.match(value):
            raise ScanError(f"{name} config digest {value!r} is not sha256")
    if scanned != shipped:
        raise ScanError(
            f"shipped image config {shipped} is not the scanned image config {scanned}: "
            "the image that was scanned is not the image that ships"
        )


#: Core's toolchain lock and this action's digest locks, beside this file in the
#: same pinned Core revision (GitHub materialises the whole revision for a
#: ``uses:`` edge), never a consumer file (AGENTS.md §26, §74).
ACTION_DIR = Path(__file__).resolve().parent
TOOLCHAIN_LOCK = ACTION_DIR.parent / "install-consumer-ci" / "toolchain-lock.json"
GRYPE_LOCK_SCHEMA = "l9.grype-image-lock/v1"
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_LOCK_KEYS = {"schema", "version", "image", "tag", "digest", "release"}


def grype_image(
    toolchain_lock: Path = TOOLCHAIN_LOCK, action_dir: Path = ACTION_DIR
) -> str:
    """The grype image reference Core locks: ``image:tag@digest``.

    The version is the toolchain lock's ``grype`` key; the digest and
    provenance are ``locks/grype-<version>.json``. A missing, symlinked or
    inconsistent lock fails closed: nothing unlocked is ever run.
    """
    if toolchain_lock.is_symlink() or not toolchain_lock.is_file():
        raise ScanError(
            f"Core toolchain lock missing beside the action ({toolchain_lock})"
        )
    lock = _load_json(toolchain_lock)
    version = lock.get("grype") if isinstance(lock, dict) else None
    if not isinstance(version, str) or not _VERSION.match(version):
        raise ScanError(
            f"toolchain lock grype must be an exact x.y.z version, got {version!r}"
        )
    path = action_dir / "locks" / f"grype-{version}.json"
    if path.is_symlink() or not path.is_file():
        raise ScanError(
            f"no digest lock for grype {version} (expected locks/{path.name}); "
            "add the lock to Core before selecting this version"
        )
    entry = _load_json(path)
    if not isinstance(entry, dict) or set(entry) != _LOCK_KEYS:
        raise ScanError(f"{path.name} must have exactly {sorted(_LOCK_KEYS)}")
    expected = {
        "schema": GRYPE_LOCK_SCHEMA,
        "version": version,
        "image": "anchore/grype",
        "tag": f"v{version}",
        "release": f"https://github.com/anchore/grype/releases/tag/v{version}",
    }
    for key, value in expected.items():
        if entry[key] != value:
            raise ScanError(f"{path.name}: {key} is {entry[key]!r}, expected {value!r}")
    if not isinstance(entry["digest"], str) or not _DIGEST.match(entry["digest"]):
        raise ScanError(f"{path.name}: digest must be sha256:<64 hex>")
    return f"{entry['image']}:{entry['tag']}@{entry['digest']}"


#: Every file the CLI touches has a fixed name under the scan directory; no
#: path is ever taken from argv. The action sets ``L9_SCAN_DIR``.
LISTING = "latest.json"
IGNORE_CONFIG = "grype.yaml"
REPORT = "evidence/grype.json"
VERDICT = "evidence/verdict.json"
ARCHIVES = {"scanned": "image.tar", "shipped": "shipped.tar"}
PUSHED_INDEX = "pushed.json"
PUSHED_MANIFEST = "pushed-manifest.json"


def scan_dir() -> Path:
    """The scan directory from ``L9_SCAN_DIR``, confined like any other path."""
    value = os.environ.get("L9_SCAN_DIR", "")
    if not value:
        raise ScanError("L9_SCAN_DIR is not set")
    return confined(value)


def _append_runner_file(variable: str, text: str) -> None:
    """Append to a runner file command (GITHUB_OUTPUT, GITHUB_STEP_SUMMARY)."""
    value = os.environ.get(variable, "")
    if value:
        with confined(value).open("a", encoding="utf-8") as handle:
            handle.write(text)


def _cmd_grype_image(_: argparse.Namespace) -> int:
    print(grype_image())
    return 0


def _cmd_db_check(_: argparse.Namespace) -> int:
    listing = _load_json(scan_dir() / LISTING)
    result = check_db_listing(listing, datetime.now(UTC))
    _append_runner_file(
        "GITHUB_OUTPUT", "".join(f"{k}={v}\n" for k, v in result.items())
    )
    print(json.dumps(result))
    return 0


def _cmd_ignores(_: argparse.Namespace) -> int:
    if not os.environ.get("L9_IGNORE_FILE"):
        raise ScanError("L9_IGNORE_FILE is not set")
    source = confined(os.environ["L9_IGNORE_FILE"])
    ignores = load_ignores(source, datetime.now(UTC).date())
    config = json.dumps(grype_config(ignores), indent=2) + "\n"
    (scan_dir() / IGNORE_CONFIG).write_text(config, "utf-8")
    print(f"{len(ignores)} ignore entries from {source}")
    return 0


def _cmd_evaluate(args: argparse.Namespace) -> int:
    directory = scan_dir()
    verdict = evaluate(_load_json(directory / REPORT), args.fail_on)
    (directory / VERDICT).write_text(json.dumps(verdict, indent=2) + "\n", "utf-8")
    text = summary_markdown(verdict, args.image, args.db_built)
    _append_runner_file("GITHUB_STEP_SUMMARY", text)
    print(text)
    if verdict["status"] != "fail":
        return 0
    print(
        f"::error::{len(verdict['blocking'])} fixable Critical "
        "vulnerabilities in the image; this run publishes and deploys nothing",
        file=sys.stderr,
    )
    return 1


def _cmd_archive_config(args: argparse.Namespace) -> int:
    name = ARCHIVES["shipped" if args.image == "shipped" else "scanned"]
    print(archive_config_digest(scan_dir() / name))
    return 0


def _cmd_platform_manifest(_: argparse.Namespace) -> int:
    print(select_platform_manifest(_load_json(scan_dir() / PUSHED_INDEX)) or "")
    return 0


def _cmd_manifest_config(_: argparse.Namespace) -> int:
    print(manifest_config_digest(_load_json(scan_dir() / PUSHED_MANIFEST)))
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    compare(args.scanned, args.shipped)
    print(f"shipped image config {args.shipped} is the scanned image")
    return 0


_COMMANDS = {
    "grype-image": _cmd_grype_image,
    "db-check": _cmd_db_check,
    "ignores": _cmd_ignores,
    "evaluate": _cmd_evaluate,
    "archive-config": _cmd_archive_config,
    "platform-manifest": _cmd_platform_manifest,
    "manifest-config": _cmd_manifest_config,
    "compare": _cmd_compare,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("grype-image", "db-check", "ignores"):
        sub.add_parser(name)
    ev = sub.add_parser("evaluate")
    ev.add_argument("--fail-on", required=True)
    ev.add_argument("--image", required=True)
    ev.add_argument("--db-built", required=True)
    ac = sub.add_parser("archive-config")
    ac.add_argument("--image", choices=sorted(ARCHIVES), required=True)
    for name in ("platform-manifest", "manifest-config"):
        sub.add_parser(name)
    cmp_ = sub.add_parser("compare")
    cmp_.add_argument("--scanned", required=True)
    cmp_.add_argument("--shipped", required=True)

    args = parser.parse_args(argv)
    try:
        return _COMMANDS[args.command](args)
    except ScanError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

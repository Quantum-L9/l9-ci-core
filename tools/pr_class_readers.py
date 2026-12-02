#!/usr/bin/env python3
"""The reader behind every declared code-docs path (CI-CLASS, Shadow opt-in 2).

A ``code_docs`` entry in ``.l9/pr-classes.json`` says "a check reads this docs
path, so a change to it is a code change". ``.l9/pr-class-readers.json`` names
that check for every entry: the reader file in the opted-in repository and an
exact line of text the reader carries while it still reads the path.

Two findings keep the list from rotting in either direction:

* **coverage**: every ``code_docs`` entry of every opted-in repository has at
  least one declared reader, and every declared entry is still a ``code_docs``
  entry. A list entry without a reader, or a reader without a list entry,
  fails.
* **readers**: each declared reader still exists in the repository and still
  contains its declared text. A reader that stops reading its path fails.

Core's own tests run both against Core's own entries (its readers are in this
checkout) and the coverage check against every repository. A consumer's
readers live in the consumer's tree, which Core's Analyze does not have, so
they are checked against a consumer checkout:

    python3 tools/pr_class_readers.py --repository Quantum-L9/Cursor-Governance \\
        --root <checkout> [--revision <sha> | --worktree]

By default each reader is read (``git cat-file``) at the repository's
``verified_at`` commit in the manifest, so an OK binds to that pin. An explicit
``--revision`` must equal it: to verify at a newer commit, record that commit
as ``verified_at`` first. ``--worktree`` reads the working tree instead and
says that its result is not bound to the pin. The exit status is 1 when any finding exists, else 0. The
tool never reaches the network.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path

SCHEMA = "l9.pr-class-readers/v1"
ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / ".l9" / "pr-class-readers.json"
CONFIG = ROOT / ".l9" / "pr-classes.json"
SHA = re.compile(r"^[0-9a-f]{40}$")
READER_KEYS = frozenset({"reader", "contains", "check"})
REPOSITORY_KEYS = frozenset({"verified_at", "entries"})

Reader = Mapping[str, str]


class ManifestError(Exception):
    """The reader manifest is not a valid ``l9.pr-class-readers/v1`` document."""


def _relative(path: object, name: str) -> str:
    if (
        not isinstance(path, str)
        or not path
        or path.startswith("/")
        or "\\" in path
        or ".." in Path(path).parts
    ):
        raise ManifestError(f"{name} must be a relative repository path")
    return path


def confined(path: Path) -> Path:
    """``path`` resolved, refused unless it lies under an allowed directory.

    A CLI path names a manifest or configuration to read. It must resolve
    inside Core's checkout, the working directory, the runner's temp directory
    or the system temp directory; a path that escapes them is refused, never
    followed.
    """
    resolved = Path(os.path.realpath(path))
    roots = [ROOT, Path.cwd(), Path(tempfile.gettempdir())]
    runner_temp = os.environ.get("RUNNER_TEMP", "")
    if runner_temp:
        roots.append(Path(runner_temp))
    for root in roots:
        base = Path(os.path.realpath(root))
        if resolved == base or resolved.is_relative_to(base):
            return resolved
    raise ManifestError(f"{path} is outside Core, the working and temp directories")


def _check_reader(where: str, reader: object) -> None:
    if not isinstance(reader, dict) or set(reader) != READER_KEYS:
        raise ManifestError(
            f"{where}: reader keys must be exactly {sorted(READER_KEYS)}"
        )
    _relative(reader["reader"], f"{where} reader")
    for key in ("contains", "check"):
        if not isinstance(reader[key], str) or not reader[key].strip():
            raise ManifestError(f"{where}: {key} must be non-empty")
    if "\n" in reader["contains"]:
        raise ManifestError(f"{where}: contains must be one line")


def _check_repository(repository: str, entry: object) -> None:
    if not isinstance(entry, dict) or set(entry) != REPOSITORY_KEYS:
        raise ManifestError(
            f"{repository}: keys must be exactly {sorted(REPOSITORY_KEYS)}"
        )
    verified_at = entry["verified_at"]
    if not isinstance(verified_at, str) or not SHA.match(verified_at):
        raise ManifestError(f"{repository}: verified_at must be a 40-hex commit")
    entries = entry["entries"]
    if not isinstance(entries, dict) or not entries:
        raise ManifestError(f"{repository}: entries must be a non-empty object")
    for glob, readers in entries.items():
        if not isinstance(readers, list) or not readers:
            raise ManifestError(f"{repository} {glob}: at least one reader is required")
        for reader in readers:
            _check_reader(f"{repository} {glob}", reader)


def load_manifest(path: Path = MANIFEST) -> dict[str, dict[str, object]]:
    """The manifest's repositories, validated; any defect raises ManifestError."""

    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ManifestError(
            f"{path.name} unreadable ({error.__class__.__name__})"
        ) from None
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise ManifestError(f"{path.name} is not {SCHEMA}")
    if set(document) != {"schema", "repositories"}:
        raise ManifestError(f"{path.name} keys must be exactly schema and repositories")
    repositories = document["repositories"]
    if not isinstance(repositories, dict):
        raise ManifestError("repositories must be an object")
    for repository, entry in repositories.items():
        _check_repository(repository, entry)
    return repositories


def _repository_coverage(
    name: str, code_docs: list[str], readers: Mapping[str, object] | None
) -> list[str]:
    if readers is None:
        return (
            [f"{name}: no readers are declared for its code_docs"] if code_docs else []
        )
    entries = readers["entries"]
    assert isinstance(entries, dict)
    findings = [
        f"{name}: code_docs {glob!r} has no declared reader"
        for glob in code_docs
        if glob not in entries
    ]
    findings += [
        f"{name}: reader declared for {glob!r}, which is not in code_docs"
        for glob in entries
        if glob not in code_docs
    ]
    return findings


def coverage_findings(
    manifest: Mapping[str, Mapping[str, object]], config: Mapping[str, object]
) -> list[str]:
    """Entries without a reader, and readers without an entry, per repository."""

    repositories = config.get("repositories")
    if not isinstance(repositories, dict):
        return ["pr-classes configuration has no repositories object"]
    declared = {
        name: entry for name, entry in repositories.items() if isinstance(entry, dict)
    }
    findings: list[str] = []
    for name, entry in sorted(declared.items()):
        code_docs = list(entry.get("code_docs") or [])
        findings += _repository_coverage(name, code_docs, manifest.get(name))
    findings += [
        f"{name}: readers declared for a repository that is not opted in"
        for name in sorted(manifest)
        if name not in declared
    ]
    return findings


def reader_findings(
    manifest: Mapping[str, Mapping[str, object]],
    repository: str,
    read: Callable[[str], str | None],
) -> list[str]:
    """Readers of ``repository`` that are missing or no longer carry their text."""

    entry = manifest.get(repository)
    if entry is None:
        return [f"{repository}: no readers are declared"]
    entries = entry["entries"]
    assert isinstance(entries, dict)
    findings: list[str] = []
    cache: dict[str, str | None] = {}
    for glob, readers in entries.items():
        for reader in readers:
            path = reader["reader"]
            if path not in cache:
                cache[path] = read(path)
            text = cache[path]
            if text is None:
                findings.append(f"{repository} {glob}: reader {path} does not exist")
            elif reader["contains"] not in text:
                findings.append(
                    f"{repository} {glob}: reader {path} no longer contains "
                    f"{reader['contains']!r} ({reader['check']})"
                )
    return findings


def worktree_reader(root: Path) -> Callable[[str], str | None]:
    def read(path: str) -> str | None:
        target = root / path
        if target.is_symlink() or not target.is_file():
            return None
        return target.read_text(encoding="utf-8", errors="replace")

    return read


def revision_reader(root: Path, revision: str) -> Callable[[str], str | None]:
    if not SHA.match(revision):
        raise ManifestError(f"revision {revision!r} is not a 40-hex commit")

    def read(path: str) -> str | None:
        # A fixed git argv, never a shell; the revision is checked above.
        completed = subprocess.run(  # noqa: S603
            ["git", "-C", str(root), "cat-file", "blob", f"{revision}:{path}"],
            check=False,
            capture_output=True,
        )
        if completed.returncode != 0:
            return None
        return completed.stdout.decode("utf-8", "replace")

    return read


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--repository", required=True, help="owner/name of the checkout"
    )
    parser.add_argument(
        "--root", required=True, type=Path, help="the repository checkout"
    )
    where = parser.add_mutually_exclusive_group()
    where.add_argument(
        "--revision",
        default="",
        help="read readers at this commit; it must be the manifest's verified_at "
        "(the default)",
    )
    where.add_argument(
        "--worktree",
        action="store_true",
        help="read readers from the working tree; not bound to verified_at",
    )
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args(argv)
    try:
        manifest = load_manifest(confined(args.manifest))
        config = json.loads(confined(args.config).read_text(encoding="utf-8"))
        pinned = manifest.get(args.repository, {}).get("verified_at", "")
        if args.worktree:
            read = worktree_reader(args.root)
            where_read = "working tree (not the verified_at pin)"
        else:
            revision = args.revision or str(pinned)
            if not revision:
                raise ManifestError(f"{args.repository}: no readers are declared")
            if revision != pinned:
                raise ManifestError(
                    f"{args.repository}: --revision {revision} is not the manifest's "
                    f"verified_at {pinned}; record the new revision in "
                    f"{args.manifest.name} to verify there"
                )
            read = revision_reader(args.root, revision)
            where_read = f"verified_at {revision}"
    except (ManifestError, OSError, ValueError) as error:
        print(f"pr-class-readers: {error}", file=sys.stderr)
        return 1
    findings = coverage_findings(manifest, config)
    findings += reader_findings(manifest, args.repository, read)
    for finding in findings:
        print(f"FAIL {finding}")
    if findings:
        return 1
    entries = manifest[args.repository]["entries"]
    assert isinstance(entries, dict)
    count = sum(len(readers) for readers in entries.values())
    print(
        f"OK {args.repository}: {len(entries)} entries, {count} readers, "
        f"at {where_read}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

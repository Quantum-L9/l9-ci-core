#!/usr/bin/env python3
"""Would the shadow scope have run every test that failed? (CI-SELECTIVE-REUSE L1)

``tools/pr_test_scope.py`` records, for three reasons a pull request ran the
whole suite, the scope it would have had (``shadow`` in ``test-scope.json``,
docs/pr-test-scope-docs-data.md). The whole suite still ran, so that run's own
test outcomes say whether the narrower scope would have been enough. This tool
reads both back from the Analyze receipt artifacts of a repository's runs and
gives each run one verdict:

``candidate``
    A test file failed or errored in the whole suite and is not among the
    files the shadow scope would have run. It is a candidate, not yet a
    mismatch: a test that also fails at the base is not this change's, and
    that is judged by whoever reads the list (the tool does not run the base).
``clean``
    The shadow scope was narrower than the whole suite, and every test file
    that failed or errored is inside it (or none did).
``unknown``
    The record says the scope would have been narrower, and the outcomes
    cannot be read: no session file of the test phase, a session line without
    ``outcomes`` (written before the plugin recorded them), or an unreadable
    archive. Never folded into ``clean``.
``not_applicable``
    No shadow record, or one that would still have been the whole suite.

It changes nothing and writes nothing to GitHub. The report goes to standard
output.

    L9_REPORT_READ_TOKEN=<actions: read> \\
        python3 tools/scope_shadow_mismatch.py --repository Quantum-L9/Cursor-Governance \\
            [--limit 200]

``--gh`` reads through the ``gh api`` command instead of a token.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any

SCHEMA = "l9.core-scope-shadow-mismatch/v1"
API = "https://api.github.com"
PER_PAGE = 100
MAX_PAGES = 50
RECEIPT_PREFIX = "l9-core-analyze-receipt-"
SCOPE_FILE = "test-scope.json"
#: The final test phase's session files (run-repository-verification
#: ``phase_report_file``): the only phase the scope narrows.
TEST_SESSION_FILES = ("pytest-sessions-test.jsonl", "pytest-sessions-test-fast.jsonl")
#: An archive larger than this is not opened; its run is ``unknown``.
MAX_ARCHIVE_BYTES = 50_000_000
MAX_MEMBER_BYTES = 20_000_000
NARROWER = ("scoped", "none")

VERDICTS = ("candidate", "clean", "unknown", "not_applicable")

Transport = Callable[[str], bytes]


class MismatchError(Exception):
    """GitHub could not be read."""


def token_transport(token: str) -> Transport:
    def get(path: str) -> bytes:
        request = urllib.request.Request(  # noqa: S310 - fixed https origin
            API + path,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
                data: bytes = response.read(MAX_ARCHIVE_BYTES + 1)
                return data
        except (urllib.error.URLError, TimeoutError) as error:
            raise MismatchError(f"GET {path}: {error}") from error

    return get


def gh_transport() -> Transport:
    def get(path: str) -> bytes:
        try:
            completed = subprocess.run(
                ["gh", "api", "--method", "GET", path],
                capture_output=True,
                check=False,
                timeout=180,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise MismatchError(f"gh api {path}: {error}") from error
        if completed.returncode != 0:
            detail = completed.stderr.decode("utf-8", "replace").strip().splitlines()
            raise MismatchError(f"gh api {path}: {(detail or ['no output'])[-1]}")
        return completed.stdout

    return get


def _json(transport: Transport, path: str) -> Any:
    try:
        return json.loads(transport(path).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise MismatchError(f"GET {path}: {error}") from error


def _is_receipt(artifact: object) -> bool:
    return (
        isinstance(artifact, dict)
        and str(artifact.get("name", "")).startswith(RECEIPT_PREFIX)
        and not artifact.get("expired")
        and isinstance(artifact.get("id"), int)
    )


def receipt_artifacts(
    transport: Transport, repository: str, limit: int
) -> list[dict[str, Any]]:
    """The newest unexpired Analyze receipt artifacts, newest first."""

    found: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        document = _json(
            transport,
            f"/repos/{repository}/actions/artifacts?per_page={PER_PAGE}&page={page}",
        )
        batch = document.get("artifacts") if isinstance(document, dict) else None
        if not isinstance(batch, list):
            raise MismatchError(f"{repository}: the artifacts listing is unreadable")
        found.extend(artifact for artifact in batch if _is_receipt(artifact))
        if len(found) >= limit or len(batch) < PER_PAGE:
            break
    return found[:limit]


def _member(archive: zipfile.ZipFile, name: str) -> bytes | None:
    """The one member whose path ends in ``name``, bounded in size."""

    matches = [
        info
        for info in archive.infolist()
        if info.filename == name or info.filename.endswith("/" + name)
    ]
    if len(matches) != 1 or matches[0].file_size > MAX_MEMBER_BYTES:
        return None
    return archive.read(matches[0])


def read_archive(
    data: bytes,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None]:
    """``(scope record, session lines of the test phase)`` from one artifact.

    Either is ``None`` when it is missing or unreadable.
    """

    if len(data) > MAX_ARCHIVE_BYTES:
        return None, None
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return None, None
    with archive:
        scope: dict[str, Any] | None = None
        raw = _member(archive, SCOPE_FILE)
        if raw is not None:
            try:
                loaded = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                loaded = None
            scope = loaded if isinstance(loaded, dict) else None
        sessions: list[dict[str, Any]] | None = None
        for name in TEST_SESSION_FILES:
            raw = _member(archive, name)
            if raw is None:
                continue
            try:
                lines = [
                    json.loads(line)
                    for line in raw.decode("utf-8").splitlines()
                    if line.strip()
                ]
            except (UnicodeDecodeError, json.JSONDecodeError):
                return scope, None
            sessions = (sessions or []) + [
                line for line in lines if isinstance(line, dict)
            ]
    return scope, sessions


def _inside(test_file: str, selected: Sequence[str]) -> bool:
    """True when a failing test's file is one of the selected files.

    A session's node ids are relative to its pytest rootdir, which may be a
    directory below the workspace; the selection is workspace-relative.
    """

    return any(path == test_file or path.endswith("/" + test_file) for path in selected)


def _not_passed(
    controllers: Sequence[Mapping[str, Any]],
) -> tuple[set[str] | None, str]:
    """The test files that failed or errored, or ``(None, reason)`` when the
    sessions cannot say."""

    files: set[str] = set()
    for line in controllers:
        outcomes = line.get("outcomes")
        if not isinstance(outcomes, Mapping):
            return None, "a session records no per-test outcomes"
        if line.get("collection_errors"):
            return None, "the session had collection errors"
        for state in ("failed", "errored"):
            listed = outcomes.get(state)
            if not isinstance(listed, list):
                return None, f"no {state} list"
            files.update(str(nodeid).split("::", 1)[0] for nodeid in listed)
    return files, ""


def judge(
    scope: Mapping[str, Any] | None, sessions: Sequence[Mapping[str, Any]] | None
) -> dict[str, Any]:
    """One run's verdict from its scope record and its test sessions."""

    shadow = scope.get("shadow") if isinstance(scope, Mapping) else None
    if not isinstance(shadow, Mapping) or shadow.get("would") not in NARROWER:
        return {"verdict": "not_applicable"}
    would = shadow.get("would_paths")
    record: dict[str, Any] = {
        "would": shadow.get("would"),
        "would_select": shadow.get("would_select"),
        "causes": shadow.get("causes"),
    }
    if not isinstance(would, list) or not all(isinstance(path, str) for path in would):
        return {
            **record,
            "verdict": "unknown",
            "reason": "the record lists no would_paths",
        }
    controllers = [line for line in sessions or () if line.get("role") == "session"]
    if not controllers:
        return {
            **record,
            "verdict": "unknown",
            "reason": "no test session was recorded",
        }
    not_passed, reason = _not_passed(controllers)
    if not_passed is None:
        return {**record, "verdict": "unknown", "reason": reason}
    outside = sorted(path for path in not_passed if not _inside(path, would))
    record["failed_files"] = len(not_passed)
    if outside:
        return {**record, "verdict": "candidate", "outside": outside}
    return {**record, "verdict": "clean"}


def collect(transport: Transport, repository: str, limit: int) -> dict[str, Any]:
    runs: list[dict[str, Any]] = []
    tally: Counter[str] = Counter()
    for artifact in receipt_artifacts(transport, repository, limit):
        run = artifact.get("workflow_run")
        entry: dict[str, Any] = {
            "artifact": artifact["name"],
            "run_id": run.get("id") if isinstance(run, dict) else None,
            "head_sha": run.get("head_sha") if isinstance(run, dict) else None,
        }
        try:
            data = transport(
                f"/repos/{repository}/actions/artifacts/{artifact['id']}/zip"
            )
        except MismatchError as error:
            entry.update({"verdict": "unknown", "reason": str(error)})
        else:
            entry.update(judge(*read_archive(data)))
        tally[entry["verdict"]] += 1
        if entry["verdict"] != "not_applicable":
            runs.append(entry)
    return {
        "repository": repository,
        "artifacts": sum(tally.values()),
        "verdicts": {verdict: tally.get(verdict, 0) for verdict in VERDICTS},
        "runs": runs,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repository", action="append", required=True)
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--gh", action="store_true", help="read through `gh api`")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be at least 1")
    if args.gh:
        transport = gh_transport()
    else:
        token = os.environ.get("L9_REPORT_READ_TOKEN", "").strip()
        if not token:
            print("L9_REPORT_READ_TOKEN is not set (or pass --gh)", file=sys.stderr)
            return 2
        transport = token_transport(token)
    try:
        repositories = [
            collect(transport, name, args.limit) for name in args.repository
        ]
    except MismatchError as error:
        print(f"scope-shadow-mismatch: {error}", file=sys.stderr)
        return 1
    document = {"schema": SCHEMA, "repositories": repositories}
    sys.stdout.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

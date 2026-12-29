"""Tell a pull request Core left unmeasured from a coverage report that went missing.

A consumer's Sonar job imports the coverage artifact its required Analyze run
uploaded (CORE-COV). Core leaves the test phase of most repositories to the
nightly full suite (TEST-NIGHTLY, ``docs/test-phase-nightly.md``), and runs a
scoped one with coverage off (``docs/pr-test-scope.md``). Such a pull request
has no coverage artifact, by Core's own decision and not because of its diff.

This module decides which of the two an absent artifact is, and only for a
``pull_request``. The evidence is the receipt the same Analyze job uploaded
(``docs/analyze-receipt.md``), never the absence itself:

* the artifact is there: coverage is imported, exactly as before;
* it is absent and the receipt records a selection that measures no coverage
  (``NOT_MEASURED``), its own or, for a job that reused an earlier run
  (``docs/receipt-reuse.md``), that run's: the scan runs without coverage, and
  says so;
* it is absent and anything else holds (no receipt, another job's receipt, a
  full test phase, an unknown scope): a real defect, refused.

Any other event is not looked at: the download step then fails on an absent
artifact, as it always did.

It takes no arguments. The environment carries ``GH_TOKEN`` (``actions: read``),
``L9_SONAR_ARTIFACT``, ``L9_SONAR_RUN_ID`` and the GitHub context. It writes
``measured`` (``true`` or ``false``) to ``GITHUB_OUTPUT`` and exits ``0``, or
exits ``1`` when the absence is not explained.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from collections.abc import Callable
from typing import Any

ARTIFACT = re.compile(r"l9-core-coverage-([0-9]+)-([0-9]+)-([A-Za-z0-9._-]+)")
REPOSITORY = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
RECEIPT_FILE = "l9-core-analyze-receipt.json"
REUSE_KEY_FILE = "l9-core-reuse-key.json"
RECEIPT_SCHEMA = "l9.core-analyze-receipt/"
MEMBER_LIMIT = 4 * 1024 * 1024
#: The receipt's ``selected_suite.action`` values under which Core's test phase
#: measures no coverage. ``full`` is not one: a full phase exports its report.
NOT_MEASURED = {
    "nightly": "Core leaves this repository's test phase to the nightly full suite",
    "scoped": "Core ran only the tests this change affects, with coverage off",
    "none": "Core's test scope found no test this change affects",
}

#: ``GET`` one REST path, as bytes.
Fetch = Callable[[str], bytes]


class Refused(Exception):
    """The absent coverage artifact is not explained: the scan must not run."""


def gh_get(path: str) -> bytes:
    """One ``gh api`` GET. ``gh`` follows the artifact redirect without the token."""

    completed = subprocess.run(
        ["gh", "api", path], check=False, capture_output=True, timeout=120
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise Refused(f"GET {path} failed: {detail[:300]}")
    return completed.stdout


def artifacts(fetch: Fetch, repository: str, run_id: str) -> dict[str, int]:
    """The run's unexpired artifacts, name to newest id."""

    try:
        document = json.loads(
            fetch(f"repos/{repository}/actions/runs/{run_id}/artifacts?per_page=100")
        )
        listed = document["artifacts"]
        if document["total_count"] > len(listed):
            raise Refused(f"run {run_id} has more artifacts than one page lists")
        found: dict[str, int] = {}
        for item in listed:
            if item["expired"] is False:
                name = str(item["name"])
                found[name] = max(int(item["id"]), found.get(name, 0))
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"the artifact list of run {run_id} is unreadable") from error
    return found


def read_bundle(archive: bytes) -> tuple[bytes, dict[str, Any], dict[str, Any]]:
    """The receipt's bytes, the receipt, and the reuse key beside it (or ``{}``)."""

    def member(bundle: zipfile.ZipFile, name: str) -> bytes:
        if bundle.getinfo(name).file_size > MEMBER_LIMIT:
            raise Refused(f"{name} is larger than {MEMBER_LIMIT} bytes")
        return bundle.read(name)

    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            raw = member(bundle, RECEIPT_FILE)
            receipt = json.loads(raw)
            keyed = REUSE_KEY_FILE in bundle.namelist()
            key = json.loads(member(bundle, REUSE_KEY_FILE)) if keyed else {}
    except (zipfile.BadZipFile, KeyError, ValueError) as error:
        raise Refused(f"the Analyze receipt is unreadable: {error}") from error
    if not isinstance(receipt, dict) or not isinstance(key, dict):
        raise Refused("the Analyze receipt is not an object")
    return raw, receipt, key


def selection(receipt: dict[str, Any], repository: str, run_id: str) -> object:
    """The test selection a receipt records, once it is bound to this run."""

    if not str(receipt.get("schema", "")).startswith(RECEIPT_SCHEMA):
        raise Refused("the Analyze receipt has an unknown schema")
    bound = {
        "repository": repository,
        "run_id": int(run_id),
        "event": "pull_request",
    }
    for field, expected in bound.items():
        if receipt.get(field) != expected:
            raise Refused(
                f"the Analyze receipt's {field} is {receipt.get(field)!r}, "
                f"not {expected!r}"
            )
    suite = receipt.get("selected_suite")
    return suite.get("action") if isinstance(suite, dict) else None


def reused_selection(
    fetch: Fetch, repository: str, key: dict[str, Any], matrix_id: str
) -> object:
    """The selection of the run whose evidence a reusing job took (RECEIPT-REUSE).

    A pull request edited without a new tree reuses its earlier run and tests
    nothing itself. The source is found by the receipt digest the reuse key
    names, so no other receipt of that run can stand for it. A source is never
    itself a reuse, so there is one hop and no more.
    """

    source = key.get("reused_from")
    run_id = str(source.get("run_id")) if isinstance(source, dict) else ""
    digest = source.get("receipt_sha256") if isinstance(source, dict) else None
    if not run_id.isdigit():
        return "not_run"
    name = re.compile(
        rf"l9-core-analyze-receipt-{run_id}-[0-9]+-{re.escape(matrix_id)}"
    )
    for candidate, identifier in artifacts(fetch, repository, run_id).items():
        if name.fullmatch(candidate) is None:
            continue
        archive = fetch(f"repos/{repository}/actions/artifacts/{identifier}/zip")
        raw, receipt, _ = read_bundle(archive)
        if hashlib.sha256(raw).hexdigest() == digest:
            return selection(receipt, repository, run_id)
    raise Refused(f"the receipt this run reused, of run {run_id}, was not found")


def decide(event: str, repository: str, name: str, run_id: str, fetch: Fetch) -> str:
    """Empty when coverage is to be imported, else why there is none to import."""

    match = ARTIFACT.fullmatch(name)
    if event != "pull_request" or match is None:
        return ""
    if match.group(1) != run_id or REPOSITORY.fullmatch(repository) is None:
        raise Refused(f"artifact {name} is not of run {run_id} in {repository!r}")
    found = artifacts(fetch, repository, run_id)
    if name in found:
        return ""
    receipt_name = f"l9-core-analyze-receipt-{name.removeprefix('l9-core-coverage-')}"
    if receipt_name not in found:
        raise Refused(f"run {run_id} holds neither {name} nor {receipt_name}")
    archive = fetch(f"repos/{repository}/actions/artifacts/{found[receipt_name]}/zip")
    _, receipt, key = read_bundle(archive)
    action = selection(receipt, repository, run_id)
    if action == "not_run":
        action = reused_selection(fetch, repository, key, match.group(3))
    if not isinstance(action, str) or action not in NOT_MEASURED:
        raise Refused(
            f"Analyze run {run_id} records test selection {action!r}, which does "
            "not say coverage was left out"
        )
    return NOT_MEASURED[action]


def summary(reason: str, run_id: str) -> str:
    return (
        "### SonarQube Cloud: coverage not measured on this pull request\n\n"
        f"{reason} (Analyze run {run_id}), so there is no coverage report for this "
        "head. The scan judges issues, security and duplication. Coverage is left "
        "out of it (`sonar.coverage.exclusions=**/*`): it is not 0%, and it is not "
        "a pass.\n"
    )


def _append(variable: str, text: str) -> None:
    path = os.environ.get(variable)
    if path:
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(text)


def main(fetch: Fetch = gh_get) -> int:
    run_id = os.environ.get("L9_SONAR_RUN_ID", "")
    name = os.environ.get("L9_SONAR_ARTIFACT", "")
    try:
        reason = decide(
            os.environ.get("GITHUB_EVENT_NAME", ""),
            os.environ.get("GITHUB_REPOSITORY", ""),
            name,
            run_id,
            fetch,
        )
    except Refused as error:
        print(
            f"::error title=Core Sonar step::coverage artifact {name} is not "
            f"available and its absence is not explained: {error}; "
            "no Sonar analysis ran",
            file=sys.stderr,
        )
        return 1
    if reason:
        print(f"::notice title=Core Sonar step::coverage not measured: {reason}")
        _append("GITHUB_STEP_SUMMARY", summary(reason, run_id))
    _append("GITHUB_OUTPUT", f"measured={'false' if reason else 'true'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

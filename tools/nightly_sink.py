#!/usr/bin/env python3
"""The nightly findings sink: code scanning, one rolling issue, a ratchet.

Pull requests are judged on new findings only (CENTRAL-DIFF, row 23), so the
findings a repository already carries need an owned destination. Each night
Core scans every campaign repository's main with no baseline and hands the
results here:

``publish``
    Uploads each SARIF file to the repository's code scanning (the system of
    record). Every run is given ``automationDetails.id`` ``l9-central/<name>/``
    first, one category per instance, so alerts deduplicate across nights and
    close themselves when the code is fixed. Waits for processing to finish; a
    rejected or unfinished upload fails.

    Only the consumer's own code is judged: before any upload, every result
    whose primary location is not a path in ``git ls-files`` of the scanned
    checkout (``--workspace``) is dropped and counted per category (the SDK
    the scan installs under ``.l9/runtime`` is untracked). A result with no
    location, or one that cannot be resolved against the tracked list, fails
    the publish and nothing is uploaded: an unknown location is never dropped
    silently nor judged as the consumer's.

``report``
    Reads the repository's open code scanning alerts in the ``l9-central/``
    categories and updates one rolling issue in place (created once, never one
    per night). The issue names the CODEOWNERS owner, the alerts that are new,
    fixed and still open against the previous night, and links each alert. The
    previous night is the snapshot the issue itself carries.

    Ratchet: the open count may not rise night over night. Findings matched
    by a live entry of Core's central finding-waiver ledger
    (``l9.finding-waivers/v1``, the same file pull-request gating reads) are
    excluded from the count, by repository, provider, rule, path and
    fingerprint; an expired entry stops excluding its finding, so the count
    rises. A rise is recorded on the issue and fails the run. The first night
    sets the baseline. A category with an instance bundle is counted by its
    findings' line-independent identities (rule, path, normalized source),
    so code that only moved is not a rise (CICV-M108).

Both subcommands call api.github.com only, under one repository's path, with
the token in ``L9_NIGHTLY_SINK_TOKEN`` (the l9-nightly-dispatch App, minted for
that repository with security-events: write, issues: write and contents:
read). Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Set, Callable, Mapping, Sequence
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nightly_apply  # noqa: E402
import remediation_items  # noqa: E402
import target_visibility  # noqa: E402

TOKEN_ENV = "L9_NIGHTLY_SINK_TOKEN"
CATEGORY_PREFIX = "l9-central/"
# org-ci.yml's CodeQL check publishes one category per language: codeql-<language>.
CODEQL_PREFIX = "codeql-"
#: The categories this sink uploads that are not a Semgrep instance, by their
#: SARIF name (the workflow's nightly-sarif/<name>.sarif). Every other
#: l9-central category is a Semgrep instance (a language or a consumer pack).
SINGLE_TOOL_CATEGORIES = frozenset(
    {"biome", "bandit", "gitleaks", "no-bytecode", "sha-pins", "actionlint"}
)
NOT_RUN_CODEQL = (
    "NOT_RUN codeql-upload {repository}: CodeQL default setup is enabled; "
    "advanced-configuration uploads are rejected (owner setting)"
)
#: GitHub's answer to the alerts of a repository that has never had an analysis (HTTP
#: 404). Code scanning is on, and tonight's upload is its first.
NO_ANALYSIS = "no analysis found"
FIRST_UPLOAD = (
    "FIRST_UPLOAD {repository}: code scanning holds no analysis yet, so there was no "
    "open alert to compare with before tonight's upload"
)
NOT_RETIRED = (
    "NOT_RETIRED {repository}: `{name}` has open alerts and no SARIF tonight; "
    "without authoritative removal evidence its alerts are kept open"
)


def category_name(category: str) -> str:
    """The instance name of an ``l9-central/<name>/`` category, either form.

    The sink uploads ``automationDetails.id`` as ``l9-central/<name>/``. GitHub
    stores as the category "everything in the string until the last forward
    slash" (docs: SARIF support, runAutomationDetails), so an alert reads back
    ``l9-central/<name>`` with no trailing slash. Both spellings name the same
    instance; anything outside ``l9-central/`` is returned unchanged.
    """
    if not category.startswith(CATEGORY_PREFIX):
        return category
    name = category[len(CATEGORY_PREFIX) :]
    return name[:-1] if name.endswith("/") else name


def tool_of(name: str) -> str:
    """The tool that owns an instance name, for the issue's per-tool counts."""
    if name.startswith(CODEQL_PREFIX):
        return "CodeQL"
    if name in SINGLE_TOOL_CATEGORIES:
        return name
    return "Semgrep"


ISSUE_TITLE = "Nightly findings (Core central scan)"
ISSUE_MARKER = "<!-- l9-nightly-findings -->"
# One line; the object may nest (per-category baselines), so it runs to the
# first "} -->", never to the first "}".
SNAPSHOT = re.compile(r"<!-- l9-nightly-snapshot (\{[^\n]*?\}) -->")
SNAPSHOT_SCHEMA = "l9.nightly-findings-snapshot/v1"
#: GitHub refuses an issue body longer than this many characters (HTTP 422).
ISSUE_BODY_LIMIT = 65_536
LEDGER_SCHEMA = "l9.finding-waivers/v1"
LEDGER_KEYS = frozenset(
    {
        "id",
        "owner",
        "reason",
        "created",
        "expires",
        "scope",
        "fingerprint",
        "source_sha256",
    }
)
SCOPE_KEYS = frozenset({"repository", "provider_id", "provider_rule_id", "path"})
REPOSITORY = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
SHA = re.compile(r"^[0-9a-f]{40}$")
NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
PROCESSING_POLLS = 30
PROCESSING_INTERVAL = 10.0

Transport = nightly_apply.Transport


class SinkError(Exception):
    """A step that cannot conclude: the run fails rather than pass silently."""


class UploadRejected(SinkError):
    """Code scanning accepted an upload (HTTP 202), then failed processing it.

    This is how a CodeQL analysis is refused while CodeQL default setup is
    enabled: the POST succeeds and processing reports "CodeQL analyses from
    advanced configurations cannot be processed when the default setup is
    enabled" (run 48508904847).
    """

    @property
    def detail(self) -> str:
        return str(self)


class UploadRefused(SinkError):
    """Code scanning refused an upload at the POST (no HTTP 202 with an id)."""

    def __init__(self, name: str, status: int) -> None:
        super().__init__(f"code scanning refused the {name} upload (HTTP {status})")
        self.detail = f"HTTP {status}"


# --- publish ------------------------------------------------------------------


def categorised(sarif: Mapping[str, Any], name: str) -> dict[str, Any]:
    """The SARIF with every run in category ``l9-central/<name>/``."""
    if not NAME.match(name):
        raise SinkError(f"invalid instance name {name!r}")
    runs = sarif.get("runs")
    if not isinstance(runs, list) or not runs:
        raise SinkError(f"SARIF for {name} has no runs")
    document = json.loads(json.dumps(sarif))
    for run in document["runs"]:
        details = run.setdefault("automationDetails", {})
        details["id"] = f"{CATEGORY_PREFIX}{name}/"
    return document


def encode(sarif: Mapping[str, Any]) -> str:
    raw = json.dumps(sarif, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(gzip.compress(raw)).decode("ascii")


#: ``uriBaseId`` values that name the scanned checkout's root (CodeQL writes
#: ``%SRCROOT%``); a location relative to anything else cannot be resolved.
SOURCE_ROOTS = frozenset({"%SRCROOT%", "SRCROOT"})
URI_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def tracked_files(workspace: Path) -> frozenset[str]:
    """``git ls-files`` of the scanned checkout: repository-relative POSIX paths."""
    try:
        completed = subprocess.run(
            ["git", "-c", "core.quotepath=off", "ls-files", "-z"],
            cwd=workspace,
            capture_output=True,
            check=False,
        )
    except OSError as error:
        raise SinkError(f"cannot list the tracked files of {workspace}: {error}")
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()[:300]
        raise SinkError(
            f"git ls-files failed in {workspace} (exit {completed.returncode}): "
            f"{detail}"
        )
    return frozenset(
        name for name in completed.stdout.decode("utf-8").split("\0") if name
    )


def _artifact_location(
    run: Mapping[str, Any], result: Mapping[str, Any]
) -> tuple[Any, Any]:
    """The ``uri`` and ``uriBaseId`` of a result's primary location.

    When the location names no ``uri``, its ``index`` into the run's
    ``artifacts`` supplies one (SARIF 2.1.0 section 3.4.5).
    """
    locations = result.get("locations")
    if not isinstance(locations, list) or not locations:
        raise SinkError(f"result {result.get('ruleId')!r} has no location")
    physical = (locations[0] or {}).get("physicalLocation") or {}
    artifact = physical.get("artifactLocation") or {}
    uri, base, index = (artifact.get(k) for k in ("uri", "uriBaseId", "index"))
    artifacts = run.get("artifacts") or []
    if uri is None and isinstance(index, int) and 0 <= index < len(artifacts):
        listed = (artifacts[index] or {}).get("location") or {}
        return listed.get("uri"), listed.get("uriBaseId", base)
    return uri, base


def _result_path(run: Mapping[str, Any], result: Mapping[str, Any]) -> str:
    """The repository-relative path of a result's primary location.

    Raises ``SinkError`` when the result has no location, or one that cannot
    be resolved against the checkout root: no ``uri``, an absolute or
    scheme-qualified URI, a ``..`` escape, or a ``uriBaseId`` other than the
    source root.
    """
    uri, base = _artifact_location(run, result)
    rule = result.get("ruleId")
    if not isinstance(uri, str) or not uri:
        raise SinkError(f"result {rule!r} has no location uri")
    if base is not None and base not in SOURCE_ROOTS:
        raise SinkError(f"result {rule!r} is relative to {base!r}, not the source root")
    if URI_SCHEME.match(uri) or uri.startswith("/"):
        raise SinkError(f"result {rule!r} has a non-relative location {uri!r}")
    path = posixpath.normpath(unquote(uri))
    if path in (".", "") or path == ".." or path.startswith(("../", "/")):
        raise SinkError(f"result {rule!r} location {uri!r} escapes the checkout")
    return path


def tracked_only(
    sarif: Mapping[str, Any], tracked: Set[str]
) -> tuple[dict[str, Any], int]:
    """The SARIF without results outside the tracked files, and how many it lost.

    One place for every tool: a result is kept only when its primary location
    is a tracked path of the scanned checkout. The input is not modified.
    Every result must resolve to a path first (``_result_path``): an
    unresolvable one fails the whole document rather than vanish or count.
    """
    document = json.loads(json.dumps(sarif))
    dropped = 0
    for run in document.get("runs") or []:
        results = run.get("results")
        if not isinstance(results, list):
            continue
        kept = [r for r in results if _result_path(run, r) in tracked]
        dropped += len(results) - len(kept)
        run["results"] = kept
    return document, dropped


def _tracked_files_only(
    files: Mapping[str, Mapping[str, Any]], tracked: Set[str]
) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Every file reduced to its tracked results, and each one's dropped count.

    All files are reduced before anything is uploaded, so one unresolvable
    location stops the whole publish with nothing sent.
    """
    reduced: dict[str, dict[str, Any]] = {}
    dropped: dict[str, int] = {}
    for name, sarif in sorted(files.items()):
        try:
            reduced[name], dropped[name] = tracked_only(sarif, tracked)
        except SinkError as error:
            raise SinkError(
                f"{name}: {error}; nothing was uploaded (an unresolvable "
                "location is neither dropped nor judged)"
            ) from None
    return reduced, dropped


def _upload(
    transport: Transport,
    repository: str,
    name: str,
    body: Mapping[str, Any],
    sleep: Callable[[float], None],
) -> tuple[str, str]:
    """POST one SARIF and wait for processing: (upload id, final state)."""
    status, response = transport(
        "POST", f"/repos/{repository}/code-scanning/sarifs", body
    )
    if status != 202 or not isinstance(response, dict) or not response.get("id"):
        raise UploadRefused(name, status)
    upload = str(response["id"])
    return upload, _await_processing(transport, repository, upload, sleep)


def publish(
    transport: Transport,
    repository: str,
    commit: str,
    ref: str,
    files: Mapping[str, Mapping[str, Any]],
    sleep: Callable[[float], None] = time.sleep,
    tracked: Set[str] | None = None,
) -> list[dict[str, Any]]:
    """Upload each named SARIF and wait for code scanning to accept it.

    With ``tracked`` (the scanned checkout's ``git ls-files``), every file is
    first reduced to its tracked results (``tracked_only``), all of them
    before any upload, so an unresolvable location stops the publish with
    nothing sent; each upload record then carries ``dropped``, the count of
    untracked results its category lost.

    A refused CodeQL upload (``codeql-<language>``), whether refused at the
    POST or rejected while processing (``UploadRejected``), does not stop the others:
    code scanning refuses CodeQL analyses while a repository's CodeQL default
    setup is enabled (docs/codeql-check.md), and that must not cost the
    repository its Semgrep, gitleaks or Biome findings. Every other category
    is uploaded first; the refusal then fails the publish, by name, so the
    night stays red until default setup is turned off. Any other refusal
    fails at once, as before.
    """
    dropped: dict[str, int] = {}
    if tracked is not None:
        files, dropped = _tracked_files_only(files, tracked)
    results: list[dict[str, Any]] = []
    refused = []
    for name, sarif in sorted(files.items()):
        body = {
            "commit_sha": commit,
            "ref": ref,
            "sarif": encode(categorised(sarif, name)),
        }
        try:
            upload, state = _upload(transport, repository, name, body, sleep)
        except (UploadRefused, UploadRejected) as error:
            # Default setup refuses a CodeQL analysis at the POST or, after
            # accepting it (HTTP 202), while processing it.
            if not name.startswith(CODEQL_PREFIX):
                raise
            refused.append(f"{name} ({error.detail})")
            continue
        record: dict[str, Any] = {"name": name, "upload": upload, "status": state}
        if name in dropped:
            record["dropped"] = dropped[name]
        results.append(record)
    if refused:
        raise SinkError(
            "code scanning refused the CodeQL upload(s) "
            + ", ".join(refused)
            + " after every other category was published; turn off the"
            " repository's CodeQL default setup (docs/codeql-check.md)"
        )
    return results


def codeql_default_setup(transport: Transport, repository: str) -> str | None:
    """The repository's CodeQL default-setup state, or None when unreadable.

    ``configured`` or ``not-configured`` (REST: code-scanning/default-setup).
    Anything else, a refusal included, is None: the caller then keeps today's
    behaviour and attempts the upload, so an unknown state fails closed.
    """
    status, response = transport(
        "GET", f"/repos/{repository}/code-scanning/default-setup", None
    )
    if status != 200 or not isinstance(response, dict):
        return None
    state = response.get("state")
    return state if state in ("configured", "not-configured") else None


def skip_default_setup_codeql(
    transport: Transport,
    repository: str,
    files: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Mapping[str, Any]], list[str]]:
    """Tonight's files without the CodeQL ones code scanning will refuse.

    Only when the repository's CodeQL default setup reads ``configured``:
    code scanning rejects "CodeQL analyses from advanced configurations ...
    when the default setup is enabled" (run 46845785547). The skip is named by
    a ``NOT_RUN`` line, never a silent pass, and every other category still
    uploads. An unreadable state skips nothing.
    """
    codeql = sorted(name for name in files if name.startswith(CODEQL_PREFIX))
    if not codeql or codeql_default_setup(transport, repository) != "configured":
        return dict(files), []
    kept = {k: v for k, v in files.items() if not k.startswith(CODEQL_PREFIX)}
    line = NOT_RUN_CODEQL.format(repository=repository)
    return kept, [f"{line} ({', '.join(codeql)})"]


def _summarise(lines: Sequence[str]) -> None:
    """Print each line and append it to the job summary when there is one."""
    for line in lines:
        print(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and lines:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("".join(f"- {line}\n" for line in lines))


def _open_categories(
    alerts: Mapping[int, Mapping[str, str]],
) -> dict[str, set[str]]:
    """Open-alert tools per non-CodeQL l9-central category.

    GitHub stores a category without its trailing slash, so a live alert reads
    ``l9-central/<name>``; ``category_name`` accepts both spellings. Only
    l9-central categories are this sink's to retire (NIGHTLY-RETIRE-FIX). The
    sink's own codeql-<language> categories are never candidates: their upload
    is skipped while CodeQL default setup is enabled (an owner setting), so
    "no file tonight" does not mean the instance is gone.
    """
    tools: dict[str, set[str]] = {}
    for alert in alerts.values():
        if not alert["category"].startswith(CATEGORY_PREFIX):
            continue
        name = category_name(alert["category"])
        if name.startswith(CODEQL_PREFIX):
            continue
        tools.setdefault(name, set()).add(str(alert.get("tool") or ""))
    return tools


def retired(
    alerts: Mapping[int, Mapping[str, str]],
    files: Mapping[str, Mapping[str, Any]],
    intended: Set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """An empty analysis per category an authoritative inventory names removed.

    A category is retired only on positive lifecycle evidence for its scanner
    instance. ``intended`` is the authoritative set of instances that should
    run for this repository; a category that is neither published tonight nor
    in ``intended`` was intentionally removed, and only it is retired, with an
    empty run whose driver is the tool that raised its alerts, so code
    scanning closes them and the issue reports them fixed.

    An empty inventory (``set()``) names no removal and is unknown evidence:
    it retires nothing, exactly like ``intended=None`` (L9-UNKNOWN-001). A
    category ``intended`` names but that produced no file tonight is a failed,
    skipped, unavailable or unknown run — never removal evidence — and its
    alerts stay open. The codeql-* protection and the single-driver rule (a
    category whose tool cannot be told is left open) are unchanged.
    """
    if not intended:
        return {}
    tools = _open_categories(alerts)
    gone = sorted(set(tools) - set(files) - set(intended))
    if not gone:
        return {}
    drivers = _tonight_drivers(files)
    version = next(
        (str(f.get("version")) for f in files.values() if f.get("version")), "2.1.0"
    )
    out: dict[str, dict[str, Any]] = {}
    for name in gone:
        (tool,) = tools[name] if len(tools[name]) == 1 else ("",)
        if tool:
            out[name] = _empty_analysis(version, drivers.get(tool, {"name": tool}))
    return out


def _tonight_drivers(
    files: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Tonight's tool drivers by name: name, informationUri and version only."""
    drivers: dict[str, dict[str, Any]] = {}
    for document in files.values():
        for run in document.get("runs") or []:
            driver = (run.get("tool") or {}).get("driver") or {}
            if driver.get("name") and driver["name"] not in drivers:
                drivers[str(driver["name"])] = {
                    key: value
                    for key, value in driver.items()
                    if key in ("name", "informationUri", "version")
                }
    return drivers


def _empty_analysis(version: str, driver: Mapping[str, Any]) -> dict[str, Any]:
    """A fresh SARIF log with one run and no results (never shared)."""
    return {
        "version": version,
        "runs": [{"tool": {"driver": {**driver, "rules": []}}, "results": []}],
    }


def _await_processing(
    transport: Transport,
    repository: str,
    upload: str,
    sleep: Callable[[float], None],
) -> str:
    for _ in range(PROCESSING_POLLS):
        status, response = transport(
            "GET", f"/repos/{repository}/code-scanning/sarifs/{upload}", None
        )
        state = (
            response.get("processing_status") if isinstance(response, dict) else None
        )
        if status == 200 and state == "complete":
            return "complete"
        if status == 200 and state == "failed":
            errors = response.get("errors") if isinstance(response, dict) else None
            raise UploadRejected(f"code scanning rejected upload {upload}: {errors}")
        sleep(PROCESSING_INTERVAL)
    raise SinkError(f"code scanning did not finish processing upload {upload}")


# --- report -------------------------------------------------------------------


class NoAnalysis(SinkError):
    """The repository has never had a code scanning analysis, so it has no alerts."""


def _unreadable_alerts(status: int, response: object) -> SinkError:
    """Why the alerts could not be read, in GitHub's own words where it gave any.

    Only the exact answer for a repository without an analysis is ``NoAnalysis``. Every
    other 404 (no such repository, no access, code scanning off) is a plain failure.
    """
    said = response.get("message") if isinstance(response, dict) else None
    detail = f": {' '.join(said.split())[:200]}" if isinstance(said, str) else ""
    error = f"cannot read code scanning alerts (HTTP {status}{detail})"
    if status == 404 and isinstance(said, str):
        if said.strip().rstrip(".").casefold() == NO_ANALYSIS:
            return NoAnalysis(error)
    return SinkError(error)


def open_alerts(transport: Transport, repository: str) -> dict[int, dict[str, str]]:
    """Open alerts in the l9-central categories, by alert number."""
    alerts: dict[int, dict[str, str]] = {}
    page = 1
    while True:
        status, response = transport(
            "GET",
            f"/repos/{repository}/code-scanning/alerts"
            f"?state=open&per_page=100&page={page}",
            None,
        )
        if status != 200 or not isinstance(response, list):
            raise _unreadable_alerts(status, response)
        for alert in response:
            record = _alert_record(alert)
            if record["category"].startswith(CATEGORY_PREFIX):
                alerts[int(alert["number"])] = record
        if len(response) < 100:
            return alerts
        page += 1


def _alert_record(alert: Mapping[str, Any]) -> dict[str, str]:
    instance = alert.get("most_recent_instance") or {}
    where = instance.get("location") or {}
    rule = alert.get("rule") or {}
    severity = rule.get("security_severity_level") or rule.get("severity") or ""
    return {
        "category": str(instance.get("category") or ""),
        # The tool that raised the alert: a retired category's empty run must
        # be that same tool, or code scanning does not close its alerts.
        "tool": str((alert.get("tool") or {}).get("name") or ""),
        "line": str(where.get("start_line") or ""),
        "rule": str(rule.get("id") or rule.get("name") or "?"),
        "severity": str(severity),
        "path": str(where.get("path") or ""),
        "url": str(alert.get("html_url") or ""),
    }


def codeowners(transport: Transport, repository: str, ref: str) -> list[str]:
    """Owners of the repository-wide ``*`` rule; empty when there is none."""
    for path in CODEOWNERS_PATHS:
        status, response = transport(
            "GET", f"/repos/{repository}/contents/{path}?ref={ref}", None
        )
        if status == 404:
            continue
        if status != 200 or not isinstance(response, dict):
            raise SinkError(f"cannot read {path} (HTTP {status})")
        text = base64.b64decode(str(response.get("content", ""))).decode(
            "utf-8", "replace"
        )
        owners: list[str] = []
        for line in text.splitlines():
            fields = line.split("#", 1)[0].split()
            if fields and fields[0] in ("*", "/*", "/**"):
                owners = fields[1:]
        return owners
    return []


def load_ledger(path: Path, repository: str, today: date) -> list[dict[str, Any]]:
    """The central ledger's entries for ``repository`` that are in force today.

    The ledger is Core's ``l9.finding-waivers/v1`` (resolve-governance), whose
    semantics the SDK owns (``l9_ci.policy.waivers``). It is read with the
    SDK's shape: a malformed ledger fails closed, and an entry not yet in force
    or past its expiry excludes nothing.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SinkError(f"finding-waiver ledger unreadable: {error}") from error
    if (
        not isinstance(data, dict)
        or set(data) != {"schema", "waivers"}
        or data["schema"] != LEDGER_SCHEMA
        or not isinstance(data["waivers"], list)
    ):
        raise SinkError(f"{path} is not a {LEDGER_SCHEMA} ledger")
    live = []
    for index, entry in enumerate(data["waivers"]):
        scope = entry.get("scope") if isinstance(entry, dict) else None
        if (
            not isinstance(entry, dict)
            or set(entry) != LEDGER_KEYS
            or not isinstance(scope, dict)
            or set(scope) != SCOPE_KEYS
            or not all(isinstance(scope[k], str) and scope[k] for k in SCOPE_KEYS)
            or not isinstance(entry["fingerprint"], str)
        ):
            raise SinkError(f"{path}: waiver {index} is malformed")
        try:
            created = date.fromisoformat(str(entry["created"]))
            expires = date.fromisoformat(str(entry["expires"]))
        except ValueError as error:
            raise SinkError(f"{path}: waiver {index} has a bad date") from error
        if scope["repository"] == repository and created <= today <= expires:
            live.append(entry)
    return live


def waived_findings(
    bundles: Mapping[str, Mapping[str, Any]], entries: Sequence[Mapping[str, Any]]
) -> dict[tuple[str, str, str, str], str]:
    """Waiver ids by alert key (category, SARIF rule, path, start line).

    A finding is waived when a live entry names its provider, provider rule,
    primary path and fingerprint. The key is what the SDK's SARIF projection
    gives the alert: ``ruleId`` is the canonical rule id, else the provider's.
    """
    waived: dict[tuple[str, str, str, str], str] = {}
    for name, bundle in bundles.items():
        for finding in bundle.get("findings") or []:
            locations = finding.get("locations") or []
            if not locations:
                continue
            path = str(locations[0].get("normalized_path") or "")
            hit = _ledger_hit(entries, finding, path)
            if hit is None:
                continue
            rule = finding.get("canonical_rule_id") or finding.get("provider_rule_id")
            line = str(locations[0].get("start_line") or "")
            key = (CATEGORY_PREFIX + name + "/", str(rule), path, line)
            waived[key] = str(hit["id"])
    return waived


def _ledger_hit(
    entries: Sequence[Mapping[str, Any]], finding: Mapping[str, Any], path: str
) -> Mapping[str, Any] | None:
    """The live ledger entry naming this finding's provider, rule, path and
    fingerprint, or None."""
    return next(
        (
            e
            for e in entries
            if e["scope"]["provider_id"] == finding.get("provider_id")
            and e["scope"]["provider_rule_id"] == finding.get("provider_rule_id")
            and e["scope"]["path"] == path
            and e["fingerprint"] == finding.get("fingerprint")
        ),
        None,
    )


def alert_key(alert: Mapping[str, str]) -> tuple[str, str, str, str]:
    return (alert["category"], alert["rule"], alert["path"], alert["line"])


def instance_key(key: tuple[str, str, str, str]) -> tuple[str, str, str, str]:
    """``key`` with its category as the instance name (``category_name``).

    The sink keys a finding by the category it uploads
    (``l9-central/<name>/``); code scanning reads the alert back without the
    trailing slash. Both sides are compared in this form, so a waiver matches
    either spelling (CICV-A3).
    """
    category, rule, path, line = key
    return (category_name(category), rule, path, line)


# --- dependency audit (pip-audit) ---------------------------------------------

DEPENDENCY_PROVIDER = "pip-audit"
ADVISORY_URL = "https://osv.dev/vulnerability/"
AUDITED = ("executed_pass", "executed_fail")


def dependency_fingerprint(name: str, version: str, vulnerability: str) -> str:
    """The ledger fingerprint of one known vulnerability in one locked package."""
    text = "\n".join((DEPENDENCY_PROVIDER, name.lower(), version, vulnerability))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def dependency_audit(
    python: str, outcome: str, packages: str, report: Path, lock_dir: Path
) -> dict[str, Any]:
    """security.yml's pip-audit step, read back: what it audited and found.

    A repository without a Python project is not applicable. Any other outcome
    than an executed audit with a readable JSON report is incomplete, and an
    incomplete audit fails the night: an unknown set is not an empty one.
    """
    if python != "true":
        return {"status": "not_applicable", "packages": 0, "lock": "", "vulns": {}}
    lock = "uv.lock" if (lock_dir / "uv.lock").is_file() else "requirements.txt"
    audit: dict[str, Any] = {"lock": lock, "packages": 0, "vulns": {}}
    if outcome not in AUDITED or not packages.isdigit():
        return {**audit, "status": "incomplete", "reason": outcome or "no outcome"}
    audit["packages"] = int(packages)
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
        dependencies = data["dependencies"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {**audit, "status": "incomplete", "reason": f"no JSON report ({error})"}
    for dependency in dependencies:
        for vuln in dependency.get("vulns") or []:
            name = str(dependency["name"]).lower()
            version = str(dependency["version"])
            key = f"{name}=={version} {vuln['id']}"
            audit["vulns"][key] = {
                "name": name,
                "version": version,
                "id": str(vuln["id"]),
                "aliases": [str(a) for a in vuln.get("aliases") or []],
                "fix_versions": [str(v) for v in vuln.get("fix_versions") or []],
            }
    if outcome == "executed_fail" and not audit["vulns"]:
        reason = "pip-audit failed without reporting a vulnerability"
        return {**audit, "status": "incomplete", "reason": reason}
    return {**audit, "status": "executed"}


def waived_dependencies(
    audit: Mapping[str, Any], entries: Sequence[Mapping[str, Any]]
) -> dict[str, str]:
    """Waiver ids by vulnerability key, from the same central ledger.

    A ledger entry waives a known vulnerability when its scope names provider
    ``pip-audit``, the vulnerability id as the rule, the audited lock as the
    path, and :func:`dependency_fingerprint` of the package, version and id.
    """
    waived: dict[str, str] = {}
    for key, vuln in audit["vulns"].items():
        fingerprint = dependency_fingerprint(vuln["name"], vuln["version"], vuln["id"])
        for entry in entries:
            scope = entry["scope"]
            if (
                scope["provider_id"] == DEPENDENCY_PROVIDER
                and scope["provider_rule_id"] == vuln["id"]
                and scope["path"] == audit["lock"]
                and entry["fingerprint"] == fingerprint
            ):
                waived[key] = str(entry["id"])
                break
    return waived


def judge_dependencies(
    previous: Mapping[str, Any] | None,
    audit: Mapping[str, Any],
    waived: Mapping[str, str],
) -> dict[str, Any]:
    """The known-vulnerability count night over night; a rise fails.

    A snapshot without a dependency record (the first night, or a repository
    that had no Python project) sets the baseline.
    """
    recorded = previous.get("dependencies") if previous else None
    before = set(recorded) if isinstance(recorded, list) else None
    verdict: dict[str, Any] = {
        "status": audit["status"],
        "reason": audit.get("reason", ""),
        "packages": audit["packages"],
        "lock": audit["lock"],
        "previous_open": None if before is None else len(before),
        "waived": dict(sorted(waived.items())),
    }
    if audit["status"] == "not_applicable":
        return {
            **verdict,
            "new": [],
            "fixed": [],
            "open": [],
            "accepted": None,
            "rose": False,
            "ratchet": "pass",
        }
    if audit["status"] == "incomplete":
        kept = sorted(before) if before is not None else None
        return {
            **verdict,
            "new": [],
            "fixed": [],
            "open": [],
            "accepted": kept,
            "rose": False,
            "ratchet": "fail",
        }
    now = set(audit["vulns"]) - set(waived)
    rose = before is not None and len(now) > len(before)
    return {
        **verdict,
        "new": sorted(now - before) if before is not None else [],
        "fixed": sorted(before - now) if before is not None else [],
        "open": sorted(now),
        "accepted": sorted(before) if rose and before is not None else sorted(now),
        "rose": rose,
        "ratchet": "fail" if rose else "pass",
    }


NOT_AUDITED = {"status": "not_applicable", "packages": 0, "lock": "", "vulns": {}}


def snapshot_of(body: str) -> dict[str, Any] | None:
    match = SNAPSHOT.search(body or "")
    if not match:
        return None
    data = json.loads(match.group(1))
    return data if data.get("schema") == SNAPSHOT_SCHEMA else None


#: Categories whose tool is advisory (docs/biome-check.md): their alerts are
#: listed in the issue but never counted, so a first night or a rise cannot
#: fail the ratchet that guards the blocking categories.
ADVISORY_CATEGORIES = frozenset({"biome", "bandit"})


#: The SDK classification modes (``l9_ci.contracts.RuleMode``) that do not
#: block: such a finding is listed as advisory, never counted. ``blocking``
#: and ``unresolved`` are counted, and so is a finding whose classification
#: cannot be found: an unknown is never advisory.
NON_BLOCKING_MODES = frozenset({"advisory", "shadow", "disabled"})


def policy_advisory_keys(
    bundles: Mapping[str, Mapping[str, Any]],
) -> set[tuple[str, str, str, str]]:
    """Alert keys whose every finding the finding policy classifies as non-blocking.

    Each instance bundle carries the SDK's own classification of each finding
    (``classifications``, ``l9.finding-classification``), made with the policy
    resolve-governance supplies (``semgrep-policy.yaml``): the same policy, and
    the same rule-level decision, as the required check. The key is the
    alert's instance name (``category_name``), SARIF rule, path and start
    line, as :func:`waived_findings` keys it. A key with any finding that is
    blocking, unresolved, or has no classification is not advisory, so a mixed
    location keeps its blocking finding counted (CICV-A3).
    """
    modes: dict[tuple[str, str, str, str], set[str]] = {}
    for name, bundle in bundles.items():
        classified = {
            str(c.get("finding_id")): str(c.get("mode") or "")
            for c in bundle.get("classifications") or []
            if isinstance(c, Mapping)
        }
        for finding in bundle.get("findings") or []:
            locations = finding.get("locations") or []
            if not locations:
                continue
            rule = finding.get("canonical_rule_id") or finding.get("provider_rule_id")
            key = (
                name,
                str(rule),
                str(locations[0].get("normalized_path") or ""),
                str(locations[0].get("start_line") or ""),
            )
            mode = classified.get(str(finding.get("finding_id")), "")
            modes.setdefault(key, set()).add(mode)
    return {key for key, found in modes.items() if found <= NON_BLOCKING_MODES}


def advisory_alerts(
    alerts: Mapping[int, Mapping[str, str]],
    bundles: Mapping[str, Mapping[str, Any]] | None = None,
) -> set[int]:
    """Alert numbers that are advisory: an advisory tool's, or a finding the
    finding policy classifies as non-blocking.

    Compared by instance name (``category_name``), so the category GitHub
    reads back without its trailing slash still matches: comparing the
    uploaded spelling exactly matched no alert, and every bandit and Biome
    alert was counted as blocking (nightly-sink run 46845785547).

    A Semgrep alert is advisory only by its own finding's classification
    (:func:`policy_advisory_keys`), never by its category: an advisory rule
    such as the SDK baseline broad-except stays listed, while a blocking rule
    in the same category stays counted (CICV-A3).
    """
    by_policy = policy_advisory_keys(bundles or {})
    return {
        n
        for n, alert in alerts.items()
        if category_name(str(alert.get("category") or "")) in ADVISORY_CATEGORIES
        or (
            category_name(str(alert.get("category") or "")),
            str(alert.get("rule") or ""),
            str(alert.get("path") or ""),
            str(alert.get("line") or ""),
        )
        in by_policy
    }


#: A finding's ratchet identity (CICV-M108). The SDK's fingerprint, and the
#: SARIF ``partialFingerprints`` built from it, hash the finding's start and
#: end lines and columns (l9-ci-sdk ``providers/semgrep/identities.py``
#: ``build_finding_fingerprint``), so code scanning gives code that merely
#: moved a new alert, and every join of an alert to its finding by start line
#: misses. Sink run 49501813453 failed l9-graphiti-memory on exactly that: an
#: unchanged broad-except moved from line 1085 to 1083 (l9-graphiti-memory#361)
#: and was counted as a rise. A bundle category is therefore counted by its
#: findings' identities instead: rule, path and the whitespace-normalized
#: source of the finding's span in the scanned checkout, with an occurrence
#: index among identical spans of the same rule in the same file. A line shift
#: keeps every identity; a second instance, or a changed span, is a new one.
IDENTITY_UNRESOLVED = "unresolved:"


def _span_text(root: Path, path: str, start: int, end: int) -> str | None:
    """The finding's lines in the checkout, each whitespace-normalized; None
    when the file or the span cannot be read (never guessed)."""
    base = root.resolve()
    target = (base / path).resolve()
    if not path or base not in target.parents:
        return None
    try:
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if start < 1 or end < start or end > len(lines):
        return None
    normalized = (" ".join(line.split()) for line in lines[start - 1 : end])
    return "\n".join(line for line in normalized if line)


def _identity(*parts: Any) -> str:
    encoded = json.dumps(list(parts), separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _primary(finding: Mapping[str, Any]) -> Mapping[str, Any]:
    locations = finding.get("locations") or [{}]
    return locations[0] if isinstance(locations[0], Mapping) else {}


def finding_identities(
    bundles: Mapping[str, Mapping[str, Any]],
    entries: Sequence[Mapping[str, Any]],
    source_root: Path,
    tracked: Set[str] | None = None,
) -> dict[str, list[str]]:
    """Per instance, the identities of tonight's counted findings.

    Counted are the findings the finding policy does not classify as
    non-blocking (an unknown or missing classification counts) and no live
    ledger entry waives: the same findings the alert-number ratchet counts,
    read from tonight's bundle rather than joined to an alert by line. With
    ``tracked`` (the checkout's ``git ls-files``), a finding outside it is not
    the consumer's and is left out, as ``publish`` drops it before upload. A
    finding whose span cannot be read gets an identity from its SDK
    fingerprint, which moves with its line: an unreadable span never passes as
    unchanged.
    """
    return {
        name: _numbered_identities(_counted_rows(bundle, entries, source_root, tracked))
        for name, bundle in bundles.items()
    }


#: One counted finding: rule, path, normalized span (None: unreadable), start
#: line, SDK fingerprint.
Row = tuple[str, str, str | None, int, str]


def _is_counted(
    finding: Mapping[str, Any],
    mode: str,
    path: str,
    entries: Sequence[Mapping[str, Any]],
    tracked: Set[str] | None,
) -> bool:
    """A finding the ratchet counts: not non-blocking, tracked, not waived."""
    if mode in NON_BLOCKING_MODES:
        return False
    if tracked is not None and path not in tracked:
        return False
    return _ledger_hit(entries, finding, path) is None


def _counted_rows(
    bundle: Mapping[str, Any],
    entries: Sequence[Mapping[str, Any]],
    source_root: Path,
    tracked: Set[str] | None,
) -> list[Row]:
    """One bundle's counted findings, with the source of their spans."""
    classified = {
        str(c.get("finding_id")): str(c.get("mode") or "")
        for c in bundle.get("classifications") or []
        if isinstance(c, Mapping)
    }
    rows: list[Row] = []
    for finding in bundle.get("findings") or []:
        where = _primary(finding)
        path = str(where.get("normalized_path") or "")
        mode = classified.get(str(finding.get("finding_id")), "")
        if not _is_counted(finding, mode, path, entries, tracked):
            continue
        rule = str(finding.get("canonical_rule_id") or finding.get("provider_rule_id"))
        start = int(where.get("start_line") or 0)
        end = int(where.get("end_line") or start)
        span = _span_text(source_root, path, start, end)
        rows.append((rule, path, span, start, str(finding.get("fingerprint"))))
    return rows


def _numbered_identities(rows: list[Row]) -> list[str]:
    """Each row's identity, numbering identical spans of one rule in one file
    in line order; an unreadable span takes the line-bearing fingerprint."""
    seen: dict[tuple[str, str, str], int] = {}
    found: list[str] = []
    for rule, path, span, _start, fingerprint in sorted(
        rows, key=lambda row: (row[0], row[1], row[2] or "", row[3])
    ):
        if span is None:
            found.append(IDENTITY_UNRESOLVED + _identity(rule, path, fingerprint))
            continue
        index = seen.get((rule, path, span), 0)
        seen[(rule, path, span)] = index + 1
        found.append(_identity(rule, path, span, index))
    return sorted(found)


IDENTITY_ALERT = "alert:"


def alert_identities(
    alerts: Mapping[int, Mapping[str, str]],
    bundles: Mapping[str, Mapping[str, Any]],
    excluded: Set[int],
) -> dict[str, list[str]]:
    """Open alerts of a bundle category that no finding tonight explains.

    An alert explains itself by a finding of tonight's bundle with its rule
    (canonical or provider id) and path, whatever the line: a finding that
    only moved leaves its old alert open beside the new one, and that alert
    is not counted twice. An alert no finding explains is counted as its own
    identity, so an alert the bundle cannot account for is never hidden by
    counting findings. ``excluded`` are the alerts listed and never counted
    (advisory, waived).
    """
    explained = {name: _rule_paths(bundle) for name, bundle in bundles.items()}
    unexplained: dict[str, list[str]] = {}
    for number, alert in sorted(alerts.items()):
        name = category_name(str(alert.get("category") or ""))
        pair = (str(alert.get("rule") or ""), str(alert.get("path") or ""))
        if number in excluded or name not in explained or pair in explained[name]:
            continue
        unexplained.setdefault(name, []).append(f"{IDENTITY_ALERT}{number}")
    return unexplained


def _rule_paths(bundle: Mapping[str, Any]) -> set[tuple[str, str]]:
    """Every (rule id, path) a bundle's findings name, by either rule id."""
    pairs: set[tuple[str, str]] = set()
    for finding in bundle.get("findings") or []:
        path = str(_primary(finding).get("normalized_path") or "")
        for rule in (finding.get("canonical_rule_id"), finding.get("provider_rule_id")):
            if rule:
                pairs.add((str(rule), path))
    return pairs


def _previous_identities(
    previous: Mapping[str, Any] | None,
) -> dict[str, list[str]] | None:
    """A snapshot's per-category accepted identities, or None before them.

    A key that is present but not ``{name: [identity]}`` fails closed, as a
    malformed category snapshot does.
    """
    if previous is None or "identities" not in previous:
        return None
    raw = previous["identities"]
    if not isinstance(raw, dict) or not all(
        isinstance(name, str)
        and isinstance(ids, list)
        and all(isinstance(i, str) for i in ids)
        for name, ids in raw.items()
    ):
        raise SinkError(
            "the previous nightly snapshot's identities are malformed; the "
            "ratchet cannot judge against an unreadable baseline"
        )
    return {name: list(ids) for name, ids in raw.items()}


def _identity_bar(
    previous: Mapping[str, Any] | None,
    before: list[str] | None,
    record: Mapping[str, Any],
) -> int | None:
    """The count a category may not exceed: its accepted identities, else its
    alert count from a snapshot written before identities, else none (a
    first night)."""
    if before is not None:
        return len(before)
    if previous is None:
        return None
    return record["previous"]


def _judge_identities(
    previous: Mapping[str, Any] | None,
    identities: Mapping[str, list[str]],
    categories: dict[str, dict[str, Any]],
    accepted_numbers: dict[str, list[int]] | None,
    tonight: Mapping[str, list[int]],
) -> dict[str, list[str]]:
    """Re-judge each bundle category by identity, in place; the accepted ids.

    The count may not rise, as before, but it is the count of tonight's
    counted identities. The bar is the previous night's accepted identities;
    a snapshot written before identities is compared once with its alert
    count for that category (the migration), and the first night of a
    category sets its baseline. A category whose count rose keeps its last
    accepted identities, so re-running cannot clear a rise.
    """
    held = _previous_identities(previous)
    accepted: dict[str, list[str]] = {}
    for name, ids in sorted(identities.items()):
        record = categories.setdefault(
            name, {"open": [], "previous": None, "rose": False}
        )
        before = held.get(name) if held is not None else None
        bar = _identity_bar(previous, before, record)
        up = bar is not None and len(ids) > bar
        added = Counter(ids) - Counter(before or [])
        record.update(
            rose=up,
            previous=bar,
            counted=len(ids),
            new_identities=sorted(added.elements()) if before is not None else [],
        )
        if not up:
            accepted[name] = list(ids)
            if accepted_numbers is not None:
                accepted_numbers[name] = list(tonight.get(name, []))
        elif before is not None:
            accepted[name] = list(before)
    return accepted


def _previous_categories(previous: Mapping[str, Any]) -> dict[str, list[int]] | None:
    """The per-category accepted alerts of a snapshot, or None for an old one.

    A snapshot written before per-category judging has no ``categories`` key.
    One that has the key but not a ``{name: [alert numbers]}`` object is
    malformed, and the ratchet fails closed rather than guess a baseline.
    """
    if "categories" not in previous:
        return None
    raw = previous["categories"]
    if not isinstance(raw, dict) or not all(
        isinstance(name, str)
        and isinstance(numbers, list)
        and all(isinstance(n, int) and not isinstance(n, bool) for n in numbers)
        for name, numbers in raw.items()
    ):
        raise SinkError(
            "the previous nightly snapshot's categories are malformed; the "
            "ratchet cannot judge against an unreadable baseline"
        )
    return {name: list(numbers) for name, numbers in raw.items()}


#: A judgement: rose, per-category records, baseline names, accepted lists
#: (None keeps the previous snapshot as the bar).
Judged = tuple[bool, dict[str, dict[str, Any]], list[str], dict[str, list[int]] | None]


def _name_of(current: Mapping[int, Mapping[str, str]], number: int) -> str:
    return category_name(str(current[number].get("category") or ""))


def _tonight_by_category(
    current: Mapping[int, Mapping[str, str]],
    now: Set[int],
    advisory: Set[int],
    uploaded: Set[str],
) -> dict[str, list[int]]:
    """Tonight's counted alerts by category, with clean uploaded categories."""
    tonight: dict[str, list[int]] = {}
    for number in sorted(now):
        tonight.setdefault(_name_of(current, number), []).append(number)
    # A category is left out only when its whole tool is advisory: one whose
    # advisory alerts are some of its rules (CICV-A3) still records a clean
    # night, so its next blocking alert is a rise.
    for name in uploaded:
        if name not in ADVISORY_CATEGORIES:
            tonight.setdefault(name, [])
    return tonight


def _judge_first_night(tonight: Mapping[str, list[int]]) -> Judged:
    """The repository's first night: every category is recorded, none judged."""
    categories = {
        name: {"open": numbers, "previous": None, "rose": False}
        for name, numbers in tonight.items()
    }
    return False, categories, [], {k: list(v) for k, v in tonight.items()}


def _judge_held(
    tonight: Mapping[str, list[int]],
    held: dict[str, list[int]],
    advisory: Set[int] = frozenset(),
) -> Judged:
    """Per category against a per-category snapshot.

    An alert advisory tonight leaves the held baseline too: it is not counted
    tonight, so leaving it in the bar would let a new blocking alert in the
    same category hide behind it (CICV-A3).
    """
    held = {
        name: [n for n in numbers if n not in advisory]
        for name, numbers in held.items()
    }
    categories: dict[str, dict[str, Any]] = {}
    baseline: list[str] = []
    accepted: dict[str, list[int]] = {}
    for name in sorted(set(tonight) | set(held)):
        numbers = tonight.get(name, [])
        if name not in held and tool_of(name) == "Semgrep":
            # Semgrep ran on every night a snapshot exists for: a Semgrep
            # category the snapshot does not hold held zero alerts, and its
            # first alert is a rise, never a first night.
            held[name] = []
        if name not in held:
            baseline.append(name)
            categories[name] = {"open": numbers, "previous": None, "rose": False}
            accepted[name] = list(numbers)
            continue
        last = held[name]
        up = len(numbers) > len(last)
        categories[name] = {"open": numbers, "previous": len(last), "rose": up}
        accepted[name] = list(last) if up else list(numbers)
    rose = any(c["rose"] for c in categories.values())
    return rose, categories, baseline, accepted


def _judge_migration(
    tonight: Mapping[str, list[int]],
    before: Set[int],
    current: Mapping[int, Mapping[str, str]],
    previous_categories: Mapping[int, str],
    advisory: Set[int] = frozenset(),
) -> Judged:
    """Once, from a snapshot without per-category baselines."""
    lookup = dict(previous_categories)
    for number in before & set(current):
        lookup.setdefault(number, _name_of(current, number))
    # An advisory alert the old snapshot accepted (bandit and Biome were
    # counted before their category matched) is not part of the bar: left in,
    # it would let a blocking rise hide behind it.
    bar = {
        n
        for n in before
        if category_name(str(lookup.get(n, ""))) not in ADVISORY_CATEGORIES
        and n not in advisory
    }
    # Semgrep was the snapshot's own subject: a Semgrep category is held
    # whether or not one of its alerts was in it, so no Semgrep instance gets
    # a first night from the migration.
    established = {category_name(lookup[n]) for n in bar if n in lookup} | {
        name for name in tonight if tool_of(name) == "Semgrep"
    }
    counted = [n for name in established for n in tonight.get(name, [])]
    rose = len(counted) > len(bar)
    categories: dict[str, dict[str, Any]] = {}
    baseline: list[str] = []
    for name in sorted(tonight):
        held = name in established
        if not held:
            baseline.append(name)
        categories[name] = {
            "open": tonight[name],
            "previous": None,
            "rose": rose and held,
        }
    # A failed migration keeps the old snapshot as the bar, so the next night
    # migrates again against the same count.
    accepted = None if rose else {k: list(v) for k, v in tonight.items()}
    return rose, categories, baseline, accepted


def judge(
    previous: Mapping[str, Any] | None,
    current: Mapping[int, Mapping[str, str]],
    waived: Mapping[int, str],
    advisory: Set[int] = frozenset(),
    *,
    uploaded: Set[str] = frozenset(),
    previous_categories: Mapping[int, str] | None = None,
    identities: Mapping[str, list[str]] | None = None,
) -> dict[str, Any]:
    """New, fixed, still-open and waived alerts, and the ratchet verdict.

    ``identities`` (:func:`finding_identities`) re-judges each bundle category
    by its findings' line-independent identities (CICV-M108): a finding that
    only moved is not a rise. Categories without a bundle stay judged by
    alert number.

    Waived alerts are open in code scanning but are not counted. Advisory
    alerts are neither counted nor waived: they are listed apart.

    The ratchet is judged per category (SINK-RATCHET-TOOL-CLASSES). A counted
    category the previous accepted night did not hold sets its own baseline
    tonight ("baseline set <name>") and is never judged a rise; a category it
    did hold fails when its count rises, exactly as the whole-repository count
    did before. ``uploaded`` names the categories published tonight, so a
    category that ran clean (no alerts) is recorded and a later alert in it is
    a rise, not a baseline.

    A snapshot from before per-category judging is migrated once: its
    categories are the categories of its alerts (``previous_categories``,
    looked up by the caller for alerts no longer open), and the categories it
    held are judged together against its count, as before. A category none of
    its alerts belonged to sets a baseline, except a Semgrep instance: Semgrep
    ran on every night a snapshot exists for, so every Semgrep category is held
    (with zero alerts when it had none) and never gets a first night.
    """
    before = set(previous.get("alerts", [])) if previous else set()
    listed = set(current) - set(waived)
    now = listed - set(advisory)
    previous_open = len(before) if previous else None

    tonight = _tonight_by_category(current, now, advisory, uploaded)
    if previous is None:
        judged = _judge_first_night(tonight)
    else:
        held = _previous_categories(previous)
        if held is not None:
            judged = _judge_held(tonight, held, advisory)
        else:
            judged = _judge_migration(
                tonight, before, current, previous_categories or {}, advisory
            )
    rose, categories, baseline, accepted_by_category = judged
    accepted_identities = None
    if identities is not None:
        accepted_identities = _judge_identities(
            previous, identities, categories, accepted_by_category, tonight
        )
        rose = any(c["rose"] for c in categories.values())

    if accepted_by_category is None:
        accepted = sorted(before)
    else:
        accepted = sorted({n for v in accepted_by_category.values() for n in v})
    return {
        "new": sorted(now - before) if previous else [],
        "fixed": sorted(before - now),
        "open": sorted(now),
        # The snapshot the next night compares with: tonight's alerts, except
        # in a category whose ratchet failed, where the last accepted night
        # stays the bar, so re-running or waiting a night cannot clear a rise.
        "accepted": accepted,
        "accepted_categories": accepted_by_category,
        "accepted_identities": accepted_identities,
        "categories": categories,
        "baseline": baseline,
        "waived": dict(sorted(waived.items())),
        "advisory": sorted(listed & set(advisory)),
        "previous_open": previous_open,
        "rose": rose,
        "ratchet": "fail" if rose else "pass",
    }


def render(
    repository: str,
    commit: str,
    owners: Sequence[str],
    alerts: Mapping[int, Mapping[str, str]],
    verdict: Mapping[str, Any],
    night: str,
    run_url: str,
    audit: Mapping[str, Any] = NOT_AUDITED,
    dropped: Mapping[str, int] | None = None,
    not_run: Sequence[str] = (),
) -> str:
    owner = " ".join(owners) if owners else "no CODEOWNERS owner for `*`"
    previous = verdict["previous_open"]
    counts = _tool_lines(verdict)
    lines = [
        ISSUE_MARKER,
        f"Core's nightly central scan of `{repository}` main (no baseline, whole tree).",
        "Findings live in code scanning; this issue tracks them night over night.",
        "",
        f"- Owner: {owner}",
        f"- Night: {night}, commit `{commit[:12]}`, run {run_url or 'n/a'}",
        *counts,
        f"- New: {len(verdict['new'])} · Fixed: {len(verdict['fixed'])}",
        f"- Waived (central finding-waiver ledger, not counted): {len(verdict['waived'])}",
        _advisory_line(verdict, alerts),
        *(
            f"- baseline set {name}: {len(verdict['categories'][name]['open'])} "
            "open, the first night for this tool (recorded, not judged)"
            for name in verdict.get("baseline", [])
        ),
        *(not_run or []),
        f"- Ratchet: **{verdict['ratchet']}**"
        + (" (first night sets the baseline)" if previous is None else ""),
        "",
    ]
    dependencies: Mapping[str, Any] = verdict.get("dependencies") or {}
    audited = dependencies.get("status", "not_applicable") != "not_applicable"
    if audited:
        at = 6 + len(counts)
        lines[at:at] = [_dependency_count(dependencies)]
    if dropped is not None:
        lines[-1:-1] = _dropped_lines(dropped)
    header = len(lines)
    if verdict["new"]:
        lines += ["### New", ""]
        lines += [_alert_line(n, alerts[n]) for n in verdict["new"]]
        lines.append("")
    if verdict["fixed"]:
        lines += ["### Fixed", ""] + [f"- #{n}" for n in verdict["fixed"]] + [""]
    still = [n for n in verdict["open"] if n not in set(verdict["new"])]
    if still:
        lines += (
            ["### Still open", ""] + [_alert_line(n, alerts[n]) for n in still] + [""]
        )
    if verdict["waived"]:
        lines += ["### Waived", ""]
        lines += [
            _alert_line(n, alerts[n]) + f" — waiver `{waiver}`"
            for n, waiver in verdict["waived"].items()
        ]
        lines.append("")
    if verdict.get("advisory"):
        lines += ["### Advisory (not counted)", ""]
        lines += [_alert_line(n, alerts[n]) for n in verdict["advisory"]]
        lines.append("")
    if audited:
        lines += _dependency_section(dependencies, audit)
    snapshot = _snapshot_line(night, commit, verdict)
    body = "\n".join([*lines, snapshot]) + "\n"
    if len(body) <= ISSUE_BODY_LIMIT:
        return body
    return _bounded(lines[:header], lines[header:], snapshot, repository, run_url)


TOOL_ORDER = ("Semgrep", "CodeQL")


def _tool_lines(verdict: Mapping[str, Any]) -> list[str]:
    """One count per counted tool; "Semgrep, open" is Semgrep's count only.

    A tool's previous night is shown when every one of its judged categories
    has a per-category previous count. The total of every counted tool keeps
    the whole-repository figure the ratchet used to judge alone.
    """
    tools: dict[str, list[str]] = {"Semgrep": []}
    categories: Mapping[str, Mapping[str, Any]] = verdict.get("categories") or {}
    for name in sorted(categories):
        tools.setdefault(tool_of(name), []).append(name)
    if not categories and verdict["open"]:
        # A verdict without per-category data: every counted alert is listed
        # under Semgrep, as before.
        tools["Semgrep"] = []
    order = [t for t in TOOL_ORDER if t in tools] + sorted(
        t for t in tools if t not in TOOL_ORDER
    )
    baseline = set(verdict.get("baseline", []))
    lines = []
    for tool in order:
        names = tools[tool]
        count = (
            sum(len(categories[n]["open"]) for n in names)
            if categories
            else len(verdict["open"])
        )
        judged = [n for n in names if n not in baseline]
        known = [categories[n]["previous"] for n in judged]
        suffix = ""
        if judged and all(isinstance(k, int) for k in known):
            suffix = f" (previous night {sum(known)})"
        lines.append(f"- {tool}, open in code scanning: **{count}**{suffix}")
    previous = verdict["previous_open"]
    lines.append(
        f"- All counted tools, open in code scanning: **{len(verdict['open'])}**"
        + ("" if previous is None else f" (previous night {previous})")
    )
    return lines


def _advisory_line(
    verdict: Mapping[str, Any], alerts: Mapping[int, Mapping[str, str]]
) -> str:
    """Advisory tools, labelled and counted apart from the ratchet."""
    per: dict[str, int] = {}
    for number in verdict.get("advisory", []):
        name = category_name(str(alerts[number].get("category") or ""))
        per[name] = per.get(name, 0) + 1
    detail = ", ".join(f"{name} {count}" for name, count in sorted(per.items()))
    return (
        f"- Advisory tools (reported, never counted): {len(verdict.get('advisory', []))}"
        + (f" ({detail})" if detail else "")
    )


def _bounded(
    header: Sequence[str],
    listing: Sequence[str],
    snapshot: str,
    repository: str,
    run_url: str,
) -> str:
    """A body within GitHub's limit: the listing is cut, the snapshot never is.

    The header and the snapshot are kept whole, so the next night's ratchet
    reads exactly the snapshot an unbounded body would carry. The listing is
    cut at a line, and a marker names how many of its entries were left out
    and where the full set is. If the header and snapshot alone do not fit,
    no body is written at all: a partial snapshot would corrupt the ratchet.
    """
    entries = sum(1 for line in listing if line.startswith("- "))
    widest = _omitted_marker(entries, repository, run_url)
    fixed = len("\n".join([*header, "", widest, "", snapshot]) + "\n")
    if fixed > ISSUE_BODY_LIMIT:
        raise SinkError(
            f"the nightly snapshot does not fit an issue body: with the summary "
            f"it is {fixed} characters, over GitHub's {ISSUE_BODY_LIMIT}-character "
            "limit; nothing was posted"
        )
    budget = ISSUE_BODY_LIMIT - fixed
    kept: list[str] = []
    for line in listing:
        if len(line) + 1 > budget:
            break
        kept.append(line)
        budget -= len(line) + 1
    omitted = entries - sum(1 for line in kept if line.startswith("- "))
    marker = _omitted_marker(omitted, repository, run_url)
    return "\n".join([*header, *kept, "", marker, "", snapshot]) + "\n"


def _dropped_lines(dropped: Mapping[str, int]) -> list[str]:
    """Per category, the untracked results dropped before upload."""
    counted = {name: n for name, n in sorted(dropped.items()) if n}
    if not counted:
        return ["- Untracked results dropped before upload: none"]
    return [
        "- Untracked results dropped before upload (not in the scanned "
        f"revision's tracked files, never counted): {sum(counted.values())}"
    ] + [
        f"  - `{name}`: {count} untracked result(s) dropped"
        for name, count in counted.items()
    ]


def _omitted_marker(omitted: int, repository: str, run_url: str) -> str:
    return (
        f"_Listing truncated to GitHub's {ISSUE_BODY_LIMIT}-character issue-body "
        f"limit: {omitted} entries omitted. The full set is in code scanning "
        f"(https://github.com/{repository}/security/code-scanning) and in the "
        f"run {run_url or 'n/a'}._"
    )


def _dependency_count(dependencies: Mapping[str, Any]) -> str:
    previous = dependencies["previous_open"]
    return (
        f"- pip-audit, known vulnerabilities: **{len(dependencies['open'])}**"
        f" in {dependencies['packages']} audited packages"
        + ("" if previous is None else f" (previous night {previous})")
    )


def _snapshot_line(night: str, commit: str, verdict: Mapping[str, Any]) -> str:
    """The issue's own record of the last accepted night, per tool."""
    snapshot = {
        "schema": SNAPSHOT_SCHEMA,
        "night": night,
        "commit": commit,
        "alerts": verdict["accepted"],
    }
    if verdict.get("accepted_categories") is not None:
        snapshot["categories"] = verdict["accepted_categories"]
    if verdict.get("accepted_identities") is not None:
        snapshot["identities"] = verdict["accepted_identities"]
    dependencies = verdict.get("dependencies")
    if dependencies and dependencies["accepted"] is not None:
        snapshot["dependencies"] = dependencies["accepted"]
    return f"<!-- l9-nightly-snapshot {json.dumps(snapshot, sort_keys=True)} -->"


def _dependency_section(
    verdict: Mapping[str, Any], audit: Mapping[str, Any]
) -> list[str]:
    lines = ["## pip-audit (full resolved lock)", ""]
    if verdict["status"] == "incomplete":
        return lines + [
            f"- **Incomplete**: {verdict['reason']}. The locked set is unknown, so "
            "the ratchet fails until a night audits it.",
            "",
        ]
    previous = verdict["previous_open"]
    lines += [
        f"- Packages audited: {verdict['packages']} from `{verdict['lock']}`",
        f"- Known vulnerabilities: **{len(verdict['open'])}**"
        + ("" if previous is None else f" (previous night {previous})")
        + f" · New: {len(verdict['new'])} · Fixed: {len(verdict['fixed'])}"
        + f" · Waived: {len(verdict['waived'])}",
        f"- Ratchet: **{verdict['ratchet']}**"
        + (" (first night sets the baseline)" if previous is None else ""),
        "",
    ]
    vulns = audit["vulns"]
    if verdict["open"]:
        lines += ["### Known vulnerabilities", ""]
        lines += [_vuln_line(vulns[key]) for key in verdict["open"]] + [""]
    if verdict["fixed"]:
        lines += ["### Fixed since the previous night", ""]
        lines += [f"- `{key}`" for key in verdict["fixed"]] + [""]
    if verdict["waived"]:
        lines += ["### Waived (central finding-waiver ledger)", ""]
        lines += [
            _vuln_line(vulns[key]) + f" — waiver `{waiver}`"
            for key, waiver in verdict["waived"].items()
        ] + [""]
    return lines


def _vuln_line(vuln: Mapping[str, Any]) -> str:
    aliases = f" ({', '.join(vuln['aliases'])})" if vuln["aliases"] else ""
    fixes = ", ".join(vuln["fix_versions"]) or "none published"
    return (
        f"- `{vuln['name']}=={vuln['version']}` "
        f"[{vuln['id']}]({ADVISORY_URL}{vuln['id']}){aliases}; fixed in: {fixes}"
    )


def _alert_line(number: int, alert: Mapping[str, str]) -> str:
    severity = f" ({alert['severity']})" if alert.get("severity") else ""
    return f"- [#{number}]({alert['url']}) `{alert['rule']}`{severity} in `{alert['path']}`"


def _is_rolling(issue: Mapping[str, Any]) -> bool:
    return "pull_request" not in issue and ISSUE_MARKER in str(issue.get("body") or "")


def find_issue(
    transport: Transport, repository: str, creator: str, inherited: str = ""
) -> dict[str, Any] | None:
    """The rolling issue this identity opened, open or closed; the newest wins.

    ``inherited`` is the identity that wrote it before: the ratchet's state is in
    that issue, so a repository that takes its nightly over goes on with it.
    """
    page = 1
    found = find_issue(transport, repository, inherited) if inherited else None
    while True:
        status, response = transport(
            "GET",
            f"/repos/{repository}/issues?state=all&creator={nightly_apply._quote(creator)}"
            f"&per_page=100&page={page}",
            None,
        )
        if status != 200 or not isinstance(response, list):
            raise SinkError(f"cannot list issues (HTTP {status})")
        rolling = [i for i in response if _is_rolling(i)]
        if found is not None:
            rolling.append(found)
        if rolling:
            found = max(rolling, key=lambda issue: int(issue["number"]))
        if len(response) < 100:
            return found
        page += 1


def report(
    transport: Transport,
    repository: str,
    commit: str,
    ref: str,
    creator: str,
    ledger: Sequence[Mapping[str, Any]],
    bundles: Mapping[str, Mapping[str, Any]],
    night: str,
    run_url: str,
    audit: Mapping[str, Any] = NOT_AUDITED,
    dropped: Mapping[str, int] | None = None,
    source_root: Path | None = None,
    inherited: str = "",
) -> dict[str, Any]:
    """Judge tonight's alerts and update the rolling issue.

    ``source_root`` is the scanned checkout: given, each bundle category is
    counted by its findings' line-independent identities (CICV-M108).
    """
    alerts = open_alerts(transport, repository)
    by_key = {
        instance_key(key): waiver
        for key, waiver in waived_findings(bundles, ledger).items()
    }
    waived = {
        number: by_key[instance_key(alert_key(alert))]
        for number, alert in alerts.items()
        if instance_key(alert_key(alert)) in by_key
    }
    owners = codeowners(transport, repository, ref)
    issue = find_issue(transport, repository, creator, inherited)
    previous = snapshot_of(str(issue.get("body") or "")) if issue else None
    advisory = advisory_alerts(alerts, bundles)
    identities = None
    if source_root is not None:
        identities = finding_identities(
            bundles, ledger, source_root, tracked_files(source_root)
        )
        for name, extra in alert_identities(
            alerts, bundles, advisory | set(waived)
        ).items():
            identities[name] = sorted(identities.get(name, []) + extra)
    verdict = judge(
        previous,
        alerts,
        waived,
        advisory,
        uploaded=frozenset(dropped or {}),
        previous_categories=_migrated_categories(
            transport, repository, previous, alerts
        ),
        identities=identities,
    )
    not_run: list[str] = []
    if codeql_default_setup(transport, repository) == "configured":
        not_run.append("- " + NOT_RUN_CODEQL.format(repository=repository))
    dependencies = judge_dependencies(
        previous, audit, waived_dependencies(audit, ledger)
    )
    verdict["dependencies"] = dependencies
    if dependencies["ratchet"] == "fail":
        verdict["ratchet"] = "fail"
    body = render(
        repository,
        commit,
        owners,
        alerts,
        verdict,
        night,
        run_url,
        audit,
        dropped,
        not_run,
    )
    number = _upsert_issue(transport, repository, issue, body)
    notes = _ratchet_notes(verdict, dependencies)
    if notes:
        note = (
            f"Ratchet failed on {night}: "
            + "; ".join(notes)
            + ". No live entry of the central finding-waiver ledger covers it. "
            f"Run: {run_url or 'n/a'}"
        )
        status, response = transport(
            "POST", f"/repos/{repository}/issues/{number}/comments", {"body": note}
        )
        if status != 201:
            raise SinkError(
                f"cannot record the ratchet on issue #{number} "
                f"({_refusal(status, response)})"
            )
    items = remediation(
        transport,
        repository,
        creator,
        alerts,
        advisory | set(waived),
        audit,
        ledger,
        run_url,
        inherited,
    )
    return {"issue": number, "remediation_items": items, **verdict}


def remediation(
    transport: Transport,
    repository: str,
    creator: str,
    alerts: Mapping[int, Mapping[str, str]],
    uncounted: Set[int],
    audit: Mapping[str, Any],
    ledger: Sequence[Mapping[str, Any]],
    run_url: str,
    inherited: str = "",
) -> dict[str, Any]:
    """One remediation item per scanner and rule (tools/remediation_items.py).

    The rolling issue above says how much is open; these are the units of
    work. Only counted findings make an item: an advisory or waived alert
    (``uncounted``) and a waived vulnerability never do. The set is complete
    for this repository, so an item whose group has no occurrence left is
    closed by tonight's scan. An incomplete dependency audit knows nothing
    about vulnerabilities, so it neither opens nor closes their items: the
    alert items alone are reconciled as a partial set.
    """
    audited = audit.get("status") in ("executed", "not_applicable")
    plan = remediation_items.security_plan(
        repository,
        alerts,
        uncounted,
        audit.get("vulns") or {} if audited else {},
        waived_dependencies(audit, ledger) if audited else (),
        tool_of,
        category_name,
        run_url,
    )
    try:
        result = remediation_items.reconcile(
            transport,
            repository,
            creator,
            plan,
            authoritative=("security",) if audited else (),
            close_evidence=(
                f"tonight's scan found no counted occurrence left ({run_url or 'n/a'})."
            ),
            max_new=SECURITY_ITEMS_PER_NIGHT,
            inherited=inherited,
        )
    except remediation_items.ItemError as error:
        raise SinkError(f"cannot publish the remediation items: {error}") from None
    return {
        name: result[name]
        if isinstance(result[name], (int, bool))
        else len(result[name])
        for name in (
            "opened",
            "reopened",
            "updated",
            "unchanged",
            "closed",
            "deferred",
            "rate_limited",
        )
    }


#: New remediation items one night may open in one repository. Every leg of
#: the sink writes at once and GitHub limits content creation, so a backlog is
#: opened over several nights, highest severity first.
SECURITY_ITEMS_PER_NIGHT = 5


def _migrated_categories(
    transport: Transport,
    repository: str,
    previous: Mapping[str, Any] | None,
    alerts: Mapping[int, Mapping[str, str]],
) -> dict[int, str] | None:
    """For a snapshot without per-category baselines, each alert's category.

    Open alerts carry theirs; an alert fixed since is read back by number.
    An alert that cannot be read fails the night: a migration that guessed a
    category could turn an established category's rise into a first night.
    """
    if previous is None or "categories" in previous:
        return None
    found: dict[int, str] = {}
    for number in sorted(set(previous.get("alerts", []))):
        if number in alerts:
            found[number] = alerts[number]["category"]
            continue
        status, response = transport(
            "GET", f"/repos/{repository}/code-scanning/alerts/{int(number)}", None
        )
        if status != 200 or not isinstance(response, dict):
            raise SinkError(
                f"cannot read code scanning alert {number}, which the previous "
                f"night's snapshot holds (HTTP {status}); its category is "
                "needed to migrate the ratchet to per-category baselines"
            )
        found[number] = _alert_record(response)["category"]
    return found


def _upsert_issue(
    transport: Transport,
    repository: str,
    issue: Mapping[str, Any] | None,
    body: str,
) -> int:
    """Open the rolling issue once; afterwards edit it in place."""
    if issue is None:
        status, response = transport(
            "POST", f"/repos/{repository}/issues", {"title": ISSUE_TITLE, "body": body}
        )
        if status != 201 or not isinstance(response, dict):
            raise SinkError(
                f"cannot open the rolling issue ({_refusal(status, response)})"
            )
        return int(response["number"])
    number = int(issue["number"])
    status, response = transport(
        "PATCH",
        f"/repos/{repository}/issues/{number}",
        {"title": ISSUE_TITLE, "body": body, "state": "open"},
    )
    if status != 200:
        raise SinkError(f"cannot update issue #{number} ({_refusal(status, response)})")
    return number


#: Token shapes GitHub issues (classic, fine-grained, App, OAuth, refresh) and
#: an Authorization value: never echoed from a response into the job log.
SECRET = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,})"
    r"|\b(?:bearer|token)\s+[A-Za-z0-9._~+/=-]{16,}",
    re.IGNORECASE,
)
REFUSAL_FIELD = 300
REFUSAL_ERRORS = 5


def _excerpt(value: Any) -> str:
    """One field of a refusal: secrets redacted first, then bounded."""
    text = SECRET.sub(
        "[redacted]", value if isinstance(value, str) else json.dumps(value)
    )
    text = " ".join(text.split())
    return text if len(text) <= REFUSAL_FIELD else text[:REFUSAL_FIELD] + "…"


def _refusal(status: int, response: Any) -> str:
    """``HTTP <status>`` and GitHub's own reason: its message and errors.

    GitHub explains a refusal in the response body; without it a 422 cannot
    be told apart from another. Each field is bounded and token-shaped strings
    are redacted, so the excerpt is safe to log and never long.
    """
    parts = _reason_parts(response)
    return f"HTTP {status}" + (f": {'; '.join(parts)}" if parts else "")


def _reason_parts(response: Any) -> list[str]:
    """The excerpted fields of a refusal body: message first, then errors."""
    if not isinstance(response, Mapping):
        return [_excerpt(response)] if response else []
    parts = [_excerpt(response["message"])] if response.get("message") else []
    errors = _error_list(response.get("errors"))
    parts += [_excerpt(_error_detail(error)) for error in errors[:REFUSAL_ERRORS]]
    if len(errors) > REFUSAL_ERRORS:
        parts.append(f"{len(errors) - REFUSAL_ERRORS} more errors")
    return parts


def _error_list(errors: Any) -> list[Any]:
    if isinstance(errors, list):
        return errors
    return [errors] if errors else []


def _error_detail(error: Any) -> Any:
    """An error entry's own message when it has one, else the whole entry."""
    if isinstance(error, Mapping) and error.get("message"):
        return error["message"]
    return error


def _ratchet_notes(
    verdict: Mapping[str, Any], dependencies: Mapping[str, Any]
) -> list[str]:
    notes = []
    risen = [
        (name, c)
        for name, c in sorted((verdict.get("categories") or {}).items())
        if c["rose"] and isinstance(c["previous"], int)
    ]
    for name, c in risen:
        notes.append(
            f"open {tool_of(name)} alerts in `{name}` rose from {c['previous']} "
            f"to {c.get('counted', len(c['open']))}"
        )
    if verdict["rose"] and not risen:
        notes.append(
            f"open alerts of the established tools rose from "
            f"{verdict['previous_open']} to {len(verdict['open'])}"
        )
    if dependencies["rose"]:
        notes.append(
            f"known vulnerabilities (pip-audit) rose from "
            f"{dependencies['previous_open']} to {len(dependencies['open'])}"
        )
    if dependencies["status"] == "incomplete":
        notes.append(f"the dependency audit is incomplete ({dependencies['reason']})")
    return notes


# --- the workflow ---------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = Path(".github/workflows/nightly-sink.yml")
SCAN = Path(".github/workflows/central-semgrep.yml")
# The scan's own enforcement is not run: the sink judges the findings (the
# ratchet), and a blocking gate would stop the job before the publication.
CUT = "      - name: Enforce central mode on SDK technical gate\n"
EVENT_LINE = "          INPUT_EVENT: ${{ inputs.event || '' }}\n"
MATRIX_ID_LINE = "          INPUT_MATRIX_ID: canary-nightly-${{ matrix.slug }}\n"
MATRIX_ID = "nightly-${{ matrix.slug }}"
LEFT_OVER = re.compile(r"\bneeds\.|\bsecrets\.(?!L9_GITHUB_READ_TOKEN\b)")
TIMEOUT = 90
AUDIT_STEPS = (
    "Detect project languages",
    "Set up Python",
    "Python dependency audit (pip-audit)",
)
AUDIT_REPORT = "${{ runner.temp }}/pip-audit.json"
AUDIT_ID = "        id: pip_audit\n"
PROJECT_DIR = "        working-directory: ${{ inputs.project-dir || '.' }}\n"
AUDIT_LEFT_OVER = re.compile(r"\b(inputs|needs)\.|github\.(event|sha|repository)\b")

HEADER = """\
# GENERATED by tools/nightly_sink.py render from central-semgrep.yml. Do not
# edit: change central-semgrep.yml (or the tool) and run `python3
# tools/nightly_sink.py render`. tests/tools/test_nightly_sink.py fails while
# this file and central-semgrep.yml disagree.
#
# Core is public, so only targets proven public run here (AGENTS.md §111,
# tools/target_visibility.py): the plan leaves every other one out, each leg
# refuses it first, and the last job reads the run back.
#
# The nightly findings sink (X4), and since the operator decision of 2026-11-21
# the only place Semgrep runs (docs/semgrep-runs-nightly.md). Each
# night every repository declared in .l9/promotion-canary.json (nightly not
# false) is checked out at its main head and scanned by central-semgrep.yml's
# steps, verbatim apart from the target identity, as a `nightly` event: a clean
# checkout, the whole tree, no baseline, every planned instance (languages and
# the consumer rulepack). The scan's own enforcement step is not run; the sink
# judges the findings. Every instance bundle is projected to
# SARIF by the SDK and uploaded to that repository's code scanning (one
# category per instance), and one rolling "Nightly findings" issue is updated
# with the new, fixed and still-open alerts. org-ci.yml's `pip-audit` check
# (inlined, not copied) audits each repository's full resolved lock, and its
# known vulnerabilities go to the same issue. org-ci.yml's `Biome` check runs
# on the whole tree, and bandit runs only here (nightly only, operator
# 2026-11-21), both advisory: their alerts are listed, never counted. An open
# Semgrep or dependency count that rises, or an incomplete audit, fails
# the run; findings a live entry of Core's central finding-waiver ledger
# (l9.finding-waivers/v1, the file the scan itself was given) matches are not
# counted. Writes use the
# l9-nightly-dispatch App, minted per repository with security-events: write
# and issues: write. Analyze steps digest: @@DIGEST@@
name: Nightly findings sink (Core)
on:
  schedule:
    - cron: "47 8 * * *"
  workflow_dispatch:
    inputs:
      repository:
        description: One declared repository (owner/name); empty runs every one
        required: false
        default: ""
        type: string
  # A repository runs this on itself through self-nightly.yml (AGENTS.md §113): the
  # plan then names one target, the calling repository, and the run is its own.
  workflow_call:
    inputs:
      project-dir:
        description: Directory of the Python project the dependency audit reads
        required: false
        default: "."
        type: string
    secrets:
      L9_GITHUB_READ_TOKEN:
        description: Organization read token; reads the scan's private Core dependencies
        required: false
permissions:
  contents: read
concurrency:
  group: nightly-sink-${{ github.ref }}
  cancel-in-progress: false
jobs:
  plan:
    name: Plan the nightly sink
    if: github.repository_owner == 'Quantum-L9'
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    permissions:
      contents: read
    outputs:
      matrix: ${{ steps.plan.outputs.matrix }}
      unresolved: ${{ steps.plan.outputs.unresolved }}
    steps:
      - uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4.2.0
        with:
          repository: Quantum-L9/l9-ci-core
          ref: ${{ job.workflow_sha }}
          persist-credentials: false
      - id: plan
        name: Resolve each repository's main head
        env:
          L9_NIGHTLY_REPOSITORY: ${{ inputs.repository || '' }}
          L9_NIGHTLY_SELF: ${{ github.repository != 'Quantum-L9/l9-ci-core' }}
          L9_CANARY_TOKEN: ${{ github.token }}
          L9_CANARY_PRIVATE_TOKEN: ${{ secrets.L9_GITHUB_READ_TOKEN }}
        run: |
          set -euo pipefail
          python3 -I tools/nightly_sink.py plan

  # A repository whose head the plan could not resolve does not stop the
  # others' legs, and never passes: this job fails the run naming each one.
  unresolved:
    name: Unresolved repositories
    needs: plan
    if: needs.plan.outputs.unresolved != ''
    runs-on: ubuntu-24.04
    timeout-minutes: 5
    permissions:
      contents: read
    steps:
      - name: Fail on every repository the plan could not resolve
        env:
          UNRESOLVED: ${{ needs.plan.outputs.unresolved }}
        run: |
          set -euo pipefail
          python3 -I -c '
          import json, os, sys
          misses = json.loads(os.environ["UNRESOLVED"])
          for miss in misses:
              print("::error::nightly plan: " + miss["repository"] + " was not run: " + miss["error"])
          sys.exit(1)
          '

  sink:
    name: Nightly ${{ matrix.repository }}
    needs: plan
    if: needs.plan.outputs.matrix != ''
    runs-on: ubuntu-24.04
    timeout-minutes: @@TIMEOUT@@
    permissions:
      contents: read
      # The scan-key shadow reads earlier sink runs' own keys; nothing else does.
      actions: read
      # Used only by a repository that runs this on itself, for its own code scanning
      # and issues (AGENTS.md section 113). Core's run writes with the App token.
      security-events: write
      issues: write
    strategy:
      fail-fast: false
      matrix: ${{ fromJSON(needs.plan.outputs.matrix) }}
    steps:
"""

SINK = """\
      # --- nightly sink (not part of central-semgrep.yml) ---
      - id: project_sarif
        name: Project every instance bundle to SARIF (SDK)
        env:
          L9_EXECUTABLE: ${{ steps.sdk.outputs.executable }}
          L9_STRICT: ${{ steps.gov.outputs.strict }}
          L9_PRIMARY_LANGUAGE: ${{ steps.language.outputs.language }}
          MATRIX_ID: @@MATRIX_ID@@
        run: |
          set -euo pipefail
          python3 -I - <<'PY'
          import os
          import re
          import shutil
          import subprocess
          import sys
          from pathlib import Path

          # The primary language's SARIF is the one the analyze steps
          # projected; every other instance (secondary languages and the
          # declared consumer rulepack) has its own bundle, projected here by
          # the same SDK. One file, so one code scanning category, per instance.
          env = os.environ
          runtime = Path(".l9/runtime", env["MATRIX_ID"])
          out = Path(env["RUNNER_TEMP"], "nightly-sarif")
          out.mkdir(parents=True, exist_ok=True)
          kept = Path(env["RUNNER_TEMP"], "nightly-bundles")
          kept.mkdir(parents=True, exist_ok=True)
          name = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
          primary = env.get("L9_PRIMARY_LANGUAGE", "")
          if not name.match(primary) or not (runtime / "results.sarif").is_file():
              sys.exit("::error::the analyze steps produced no primary SARIF")
          shutil.copyfile(runtime / "results.sarif", out / (primary + ".sarif"))
          shutil.copyfile(runtime / "finding-bundle.json", kept / (primary + ".json"))
          print("instance " + primary + ": results.sarif")
          errors = []
          bundles = sorted((runtime / "required-instances").glob("*/finding-bundle.json"))
          for bundle in bundles:
              instance = bundle.parent.name
              if instance == primary or not name.match(instance):
                  errors.append("unexpected instance directory " + instance)
                  continue
              shutil.copyfile(bundle, kept / (instance + ".json"))
              command = [env["L9_EXECUTABLE"], "bundle", "project-sarif",
                         "--input", str(bundle), "--output", str(out / (instance + ".sarif"))]
              if env.get("L9_STRICT") == "true":
                  command.append("--strict")
              code = subprocess.run(command, check=False).returncode
              if code != 0:
                  errors.append("instance " + instance + ": projection exited " + str(code))
              else:
                  print("instance " + instance + ": projected")
          for error in errors:
              print("::error::" + error, file=sys.stderr)
          sys.exit(1 if errors else 0)
          PY

@@BIOME@@
      - name: Project Biome's SARIF for code scanning
        if: ${{ !cancelled() && steps.biome_check.outcome == 'success' }}
        run: |
          set -euo pipefail
          python3 -I - <<'PY'
          import json
          import os
          from pathlib import Path

          # Biome writes absolute file URIs; code scanning needs them relative
          # to the repository. Its alerts are one more category, beside each
          # Semgrep instance's: l9-central/biome/.
          source = Path(os.environ["RUNNER_TEMP"], "biome.sarif")
          if not source.is_file():
              print("Biome wrote no SARIF (no Biome configuration): no biome category tonight")
              raise SystemExit(0)
          root = Path(os.environ["GITHUB_WORKSPACE"]).resolve().as_uri() + "/"
          sarif = json.loads(source.read_text(encoding="utf-8"))
          for run in sarif.get("runs", []):
              for result in run.get("results", []):
                  for location in result.get("locations", []):
                      artifact = location.get("physicalLocation", {}).get("artifactLocation", {})
                      uri = str(artifact.get("uri", ""))
                      if uri.startswith(root):
                          artifact["uri"] = uri[len(root):]
                      elif uri.startswith("/"):
                          artifact["uri"] = os.path.relpath(uri, os.environ["GITHUB_WORKSPACE"])
          out = Path(os.environ["RUNNER_TEMP"], "nightly-sarif", "biome.sarif")
          out.parent.mkdir(parents=True, exist_ok=True)
          out.write_text(json.dumps(sarif), encoding="utf-8")
          print("instance biome: projected")
          PY

@@GITLEAKS@@
@@HYGIENE@@
@@CODEQL@@
@@ACTIONLINT@@
      - name: Project CodeQL's SARIF for code scanning
        if: ${{ !cancelled() && steps.codeql_analyze.outcome == 'success' }}
        env:
          LANGUAGES: ${{ steps.codeql_scope.outputs.languages }}
          RESULTS: ${{ steps.codeql_analyze.outputs.directory }}
        run: |
          set -euo pipefail
          # One category per language, beside each Semgrep instance's:
          # l9-central/codeql-<language>/. The whole tree, so every result.
          mkdir -p "${RUNNER_TEMP}/nightly-sarif"
          for language in ${LANGUAGES}; do
            cp "${RESULTS}/head-${language}.sarif" "${RUNNER_TEMP}/nightly-sarif/codeql-${language}.sarif"
            echo "instance codeql-${language}: projected"
          done

      # npm audit (P0 C.3): moved here from org-ci.yml, where it was a
      # pull-request check of its own that never audited (opt-in, and
      # L9_NPM_AUDIT was never "true"). The capability is kept and stays off,
      # stated explicitly: each night reports "not applicable: npm audit is
      # opt-in and not enabled" until Core sets L9_NPM_AUDIT to "true"; then
      # it audits the whole lock at --audit-level=high.
      - name: Node dependency audit (npm audit)
        id: npm_audit
        if: ${{ !cancelled() }}
        env:
          L9_NPM_AUDIT: "false"
        run: |
          set -euo pipefail
          summary() { echo "- npm-audit (opt-in, blocking when enabled): $1" >> "$GITHUB_STEP_SUMMARY"; echo "npm-audit: $1"; }
          if [ "${L9_NPM_AUDIT}" != "true" ]; then
            summary "not applicable: npm audit is opt-in and not enabled"
            exit 0
          fi
          if [ ! -f package.json ]; then
            summary "not applicable: no Node project (no package.json)"
            exit 0
          fi
          if [ ! -f package-lock.json ]; then
            echo "::error file=package.json,title=npm-audit::npm audit needs package-lock.json beside package.json"
            exit 1
          fi
          status=0
          npm audit --audit-level=high || status=$?
          if [ "${status}" -eq 0 ]; then
            summary "pass: no high or critical advisory"
          else
            summary "findings: npm audit exited ${status} at --audit-level=high"
            echo "::error file=package-lock.json,title=npm-audit::npm audit found high or critical advisories (exit ${status}); see the log"
          fi
          exit "${status}"

@@AUDIT@@
      - name: Summarize the dependency audit
        if: ${{ !cancelled() }}
        env:
          REPOSITORY: ${{ matrix.repository }}
          PYTHON_PROJECT: ${{ steps.detect.outputs.python }}
          OUTCOME: ${{ steps.pip_audit.outputs.outcome }}
          PACKAGES: ${{ steps.pip_audit.outputs.packages }}
        run: |
          set -euo pipefail
          line="pip-audit ${REPOSITORY}: python=${PYTHON_PROJECT:-?} outcome=${OUTCOME:-none} packages=${PACKAGES:-0}"
          echo "${line}"
          echo "- ${line}" >> "${GITHUB_STEP_SUMMARY}"

      # bandit runs nightly only, advisory (operator, 2026-11-21; it is not a
      # pull-request check). The whole default branch, every severity and
      # confidence; tests are excluded at any depth (a measured 3,581 of
      # 4,694 Cursor-Governance findings sat in nested test paths). Findings
      # go to code scanning (l9-central/bandit/, listed, never counted) and
      # the complete JSON report is kept as an artifact, so bandit can be
      # compared with SonarCloud before it is promoted or retired. Exit 0 (no
      # finding) and 1 (findings) are both a completed scan; anything else is
      # a scan that did not complete and fails the step.
      - id: bandit
        name: Python static security scan (bandit, nightly, advisory)
        if: ${{ !cancelled() && steps.detect.outputs.python == 'true' }}
        run: |
          set -euo pipefail
          python -m pip install --only-binary :all: "bandit[sarif]==1.8.6"
          exclude="./venv,./.venv,./.l9/runtime,./tests,./build,./dist,*/tests/*,*/test_*.py"
          sarif_dir="${RUNNER_TEMP}/nightly-sarif"
          mkdir -p "${sarif_dir}"
          for format in json sarif; do
            target="${RUNNER_TEMP}/bandit.json"
            [ "${format}" = "sarif" ] && target="${sarif_dir}/bandit.sarif"
            status=0
            bandit -q -r . -f "${format}" -o "${target}" --exclude "${exclude}" || status=$?
            if [ "${status}" -gt 1 ]; then
              echo "::error title=bandit::bandit -f ${format} exited ${status}: the scan did not complete"
              exit "${status}"
            fi
          done
          python3 -I - "${RUNNER_TEMP}/bandit.json" <<'PY'
          import json
          import os
          import sys
          from collections import Counter

          data = json.load(open(sys.argv[1], encoding="utf-8"))
          results = data.get("results", [])
          by = Counter((r.get("issue_severity", "?"), r.get("issue_confidence", "?")) for r in results)
          line = (
              f"- bandit (nightly, advisory): {len(results)} finding(s); "
              + ", ".join(f"{s}/{c}: {n}" for (s, c), n in sorted(by.items()))
          )
          print(line)
          with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
              stream.write(line + "\\n")
          PY

      - name: Keep bandit's full JSON report
        if: ${{ !cancelled() && steps.bandit.outcome == 'success' }}
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: bandit-${{ matrix.slug }}
          path: ${{ runner.temp }}/bandit.json
          if-no-files-found: error
          retention-days: 30

      # Each sink step runs only when the one it depends on succeeded, so a
      # failed dependency audit still reaches the issue, while a failed or
      # partial upload never writes a stale state into its snapshot.
      - id: sink_tool
        name: Fetch the sink tool (Core, this run's revision)
        # A Biome, gitleaks, no-bytecode, sha-pins, CodeQL, actionlint or
        # bandit run that failed (not one with findings: here each reports
        # findings instead of failing) would drop its category and so close
        # its alerts: nothing publishes.
        if: ${{ !cancelled() && steps.project_sarif.outcome == 'success' && steps.biome_check.outcome != 'failure' && steps.gitleaks.outcome != 'failure' && steps.no_bytecode.outcome != 'failure' && steps.sha_pins.outcome != 'failure' && steps.codeql_analyze.outcome != 'failure' && steps.actionlint_check.outcome != 'failure' && steps.bandit.outcome != 'failure' }}
        env:
          # This file's commit: github.sha is the calling repository's when it is called.
          REVISION: ${{ job.workflow_sha }}
          TOKEN: ${{ github.token }}
        run: |
          set -euo pipefail
          core="${RUNNER_TEMP}/nightly-core"
          mkdir -p "${core}"
          cd "${core}"
          git init -q .
          git remote add origin "https://github.com/Quantum-L9/l9-ci-core.git"
          auth_header="Authorization: Basic $(printf 'x-access-token:%s' "${TOKEN}" | base64 | tr -d '\\n')"
          git -c protocol.version=2 \\
              -c "http.https://github.com/.extraheader=${auth_header}" \\
              fetch -q --depth=1 origin "${REVISION}"
          git checkout -q --detach FETCH_HEAD
          test "$(git rev-parse HEAD)" = "${REVISION}"

      # SHADOW (docs/nightly-sink-reuse.md, tools/sink_reuse.py): record what each
      # scanner was given and what it found, and whether an earlier night already
      # scanned this revision the same way. It skips nothing, no sink step waits on
      # it, and the key holds digests and counts, no finding.
      - id: scan_key
        name: Record the scan key (shadow)
        if: ${{ !cancelled() && steps.sink_tool.outcome == 'success' }}
        env:
          GH_TOKEN: ${{ github.token }}
          SCAN_REPOSITORY: ${{ matrix.repository }}
          SCAN_REVISION: ${{ matrix.revision }}
          SCAN_SLUG: ${{ matrix.slug }}
        run: |
          set -euo pipefail
          python3 -I "${RUNNER_TEMP}/nightly-core/tools/sink_reuse.py" record \\
            || echo "sink reuse shadow: the tool did not finish; a key it had written is still kept"

      - name: Keep the scan key (shadow)
        if: ${{ !cancelled() && steps.scan_key.outcome == 'success' }}
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: l9-sink-scan-key-${{ matrix.revision }}-${{ github.run_attempt }}-${{ matrix.slug }}
          path: ${{ runner.temp }}/l9-sink-scan-key/
          if-no-files-found: ignore
          retention-days: 14

      # Core's own run only: it writes to other repositories. A repository that runs
      # this on itself writes with its own github.token, and no App key exists there.
      # Minting fails when the App's installation lacks a requested
      # permission or the repository, so a missing grant stops here.
      - id: sink_token
        name: Mint the sink token for this repository (GitHub App)
        if: ${{ !cancelled() && github.repository == 'Quantum-L9/l9-ci-core' && steps.sink_tool.outcome == 'success' }}
        uses: actions/create-github-app-token@acaece7d8da19e4b5d04e168913c70a76932682e # v3.5.0
        with:
          app-id: ${{ vars.L9_NIGHTLY_APP_ID }}
          private-key: ${{ secrets.L9_NIGHTLY_APP_PRIVATE_KEY }}
          owner: ${{ github.repository_owner }}
          repositories: ${{ matrix.name }}
          permission-security-events: write
          permission-issues: write
          permission-contents: read

      - id: upload_sarif
        name: Upload SARIF to code scanning
        if: ${{ !cancelled() && steps.sink_tool.outcome == 'success' && (steps.sink_token.outcome == 'success' || github.repository != 'Quantum-L9/l9-ci-core') }}
        env:
          L9_NIGHTLY_SINK_TOKEN: ${{ steps.sink_token.outputs.token || github.token }}
          GITHUB_TOKEN: ""
          GH_TOKEN: ""
          REPOSITORY: ${{ matrix.repository }}
          REVISION: ${{ matrix.revision }}
          BRANCH: ${{ matrix.branch }}
        run: |
          set -euo pipefail
          python3 -I "${RUNNER_TEMP}/nightly-core/tools/nightly_sink.py" publish \\
            --repository "${REPOSITORY}" \\
            --commit "${REVISION}" \\
            --ref "refs/heads/${BRANCH}" \\
            --sarif-dir "${RUNNER_TEMP}/nightly-sarif" \\
            --workspace "${GITHUB_WORKSPACE}" \\
            --dropped-file "${RUNNER_TEMP}/nightly-dropped.json"

      - name: Update the nightly findings issue and apply the ratchet
        if: ${{ !cancelled() && steps.upload_sarif.outcome == 'success' }}
        env:
          L9_NIGHTLY_SINK_TOKEN: ${{ steps.sink_token.outputs.token || github.token }}
          GITHUB_TOKEN: ""
          GH_TOKEN: ""
          REPOSITORY: ${{ matrix.repository }}
          REVISION: ${{ matrix.revision }}
          BRANCH: ${{ matrix.branch }}
          CREATOR: ${{ steps.sink_token.outputs.app-slug || 'github-actions' }}[bot]
          # Whose rolling issue, and so whose ratchet state, a repository goes on
          # with when it runs this on itself: Core's App wrote it until then.
          INHERITED_CREATOR: ${{ github.repository != 'Quantum-L9/l9-ci-core' && 'l9-nightly-dispatch[bot]' || '' }}
          # The central ledger the scan above was given (resolve-governance).
          L9_FINDING_WAIVERS: ${{ steps.gov.outputs['finding-waivers'] }}
          PYTHON_PROJECT: ${{ steps.detect.outputs.python }}
          PROJECT_DIR: ${{ inputs.project-dir || '.' }}
          PIP_AUDIT_OUTCOME: ${{ steps.pip_audit.outputs.outcome }}
          PIP_AUDIT_PACKAGES: ${{ steps.pip_audit.outputs.packages }}
          RUN_URL: ${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}
        run: |
          set -euo pipefail
          core="${RUNNER_TEMP}/nightly-core"
          python3 -I "${core}/tools/nightly_sink.py" report \\
            --repository "${REPOSITORY}" \\
            --commit "${REVISION}" \\
            --ref "refs/heads/${BRANCH}" \\
            --creator "${CREATOR}" \\
            --inherited-creator "${INHERITED_CREATOR}" \\
            --ledger "${L9_FINDING_WAIVERS}" \\
            --bundle-dir "${RUNNER_TEMP}/nightly-bundles" \\
            --python-project "${PYTHON_PROJECT}" \\
            --pip-audit-outcome "${PIP_AUDIT_OUTCOME}" \\
            --pip-audit-packages "${PIP_AUDIT_PACKAGES}" \\
            --pip-audit-report "${RUNNER_TEMP}/pip-audit.json" \\
            --lock-dir "${GITHUB_WORKSPACE}" \\
            --project-dir "${PROJECT_DIR}" \\
            --dropped-file "${RUNNER_TEMP}/nightly-dropped.json" \\
            --run-url "${RUN_URL}"
"""


def _canary() -> Any:
    import promotion_canary  # noqa: PLC0415 — render and plan only

    return promotion_canary


def sink_steps(scan: str) -> str:
    """The scan's steps (central-semgrep.yml) as a nightly scan of the matrix
    repository, up to its own enforcement."""
    pc = _canary()
    try:
        steps = pc.retarget(pc.analyze_steps(scan), "nightly")
    except pc.CanaryError as error:
        raise SinkError(str(error)) from error
    for old, new in (
        (EVENT_LINE, "          INPUT_EVENT: nightly\n"),
        (MATRIX_ID_LINE, f"          INPUT_MATRIX_ID: {MATRIX_ID}\n"),
    ):
        if steps.count(old) != 1:
            raise SinkError(f"{SCAN}'s steps no longer contain {old.strip()!r} once")
        steps = steps.replace(old, new)
    lines = steps.splitlines(keepends=True)
    try:
        cut = lines.index(CUT)
    except ValueError as error:
        raise SinkError(f"{SCAN}'s steps have no {CUT.strip()!r} step") from error
    while cut and (
        not lines[cut - 1].strip() or lines[cut - 1].lstrip().startswith("#")
    ):
        cut -= 1
    kept = "".join(lines[:cut]).rstrip("\n") + "\n"
    # The sink declares only `repository`: every other input is its default.
    kept = pc.undeclared_defaults(kept, frozenset({"repository"}))
    left = [
        line.strip()
        for line in kept.splitlines()
        if not line.lstrip().startswith("#") and LEFT_OVER.search(line)
    ]
    if left:
        raise SinkError(
            "references the nightly sink cannot satisfy: " + "; ".join(left)
        )
    return kept


#: org-ci.yml's one scanner job (P0 C.3): each scanner is a segment of its
#: steps, opened by a ``# --- scanner: <name> ---`` line.
SCANNERS_JOB = "scanners"
SCANNER_MARKER = re.compile(
    r"(?m)^ {6}# --- scanner(?:: (?P<name>[a-z-]+)| verdicts) ---\n"
)
#: The consolidation's guards, in the one form org-ci.yml writes them: a
#: scanner step runs whatever an earlier scanner concluded. A night runs each
#: check as its own generated section, so the guard is dropped and each
#: section keeps (or adds) the gate it always had.
_GUARD_ALONE = "        if: ${{ !cancelled() }}\n"
_GUARD_FOLDED = "          !cancelled() &&\n"
_GUARD_WRAPPED = re.compile(
    r"(?m)^ {8}if: \$\{\{ !cancelled\(\) && \((?P<expr>.+)\) \}\}$"
)


def unguard(text: str) -> str:
    """A scanner segment's steps as they were before the consolidation."""
    text = text.replace(_GUARD_ALONE, "").replace(_GUARD_FOLDED, "")
    return _GUARD_WRAPPED.sub(lambda m: "        if: " + m.group("expr"), text)


def scanner_workflow(org_ci: str, scanner: str) -> str:
    """One scanner of org-ci.yml's `scanners` job, as a one-job workflow.

    The segment's steps, unguarded (:func:`unguard`), under a job named for
    the scanner: what each nightly section inlined before the scanners were
    one job, so the night runs exactly the steps a pull request runs.
    """
    pc = _canary()
    blocks = pc.job_blocks(org_ci)
    if SCANNERS_JOB not in blocks:
        raise SinkError("org-ci.yml has no `scanners` job to run nightly")
    workflow = "on:\n  workflow_call:\njobs:\n  scanners:\n" + blocks[SCANNERS_JOB]
    try:
        steps, _, timeout = pc._single_job(workflow, "org-ci.yml job 'scanners'")
    except pc.CanaryError as error:
        raise SinkError(str(error)) from error
    markers = list(SCANNER_MARKER.finditer(steps))
    found = [i for i, m in enumerate(markers) if m.group("name") == scanner]
    if len(found) != 1:
        raise SinkError(f"org-ci.yml's scanners job has no one {scanner!r} segment")
    index = found[0]
    end = markers[index + 1].start() if index + 1 < len(markers) else len(steps)
    segment = unguard(steps[markers[index].end() : end])
    # The segment opens with its comments; a step starts at its first `- `.
    first = re.search(r"(?m)^ {6}- ", segment)
    if first is None:
        raise SinkError(f"org-ci.yml's {scanner!r} segment has no step")
    return (
        f"on:\n  workflow_call:\njobs:\n  {scanner}:\n"
        f"    runs-on: ubuntu-24.04\n    timeout-minutes: {timeout}\n"
        "    permissions:\n      contents: read\n    steps:\n"
        + segment[first.start() :].rstrip("\n")
        + "\n"
    )


def pip_audit_workflow(org_ci: str) -> str:
    """org-ci.yml's `pip-audit` scanner as a one-job workflow (its source)."""
    return scanner_workflow(org_ci, "pip-audit")


def audit_steps(security: str) -> str:
    """The `pip-audit` check's dependency audit, as the nightly runs it.

    ``security`` is the one-job workflow of org-ci.yml's `pip-audit` check
    (``pip_audit_workflow``). Its detection, Python and pip-audit steps are
    taken verbatim, never copied by hand, so the nightly audits exactly what
    the pull-request gate audits. Only the event identity is resolved: the nightly
    is not a pull request, merge group or push, so the step audits the full
    resolved lock (row 23), and the ``pip-audit-report`` input asks it for a
    JSON report. With a report path the step ends cleanly on pip-audit's
    "vulnerabilities found" exit, so a vulnerable lock reaches the ratchet;
    any other failure (no lock, an export that fails) fails the step, and the
    sink steps after it still run, so the issue records the incomplete audit
    and the report step fails the night.
    """
    pc = _canary()
    try:
        steps, _, _ = pc._single_job(security, "org-ci.yml job 'pip-audit'")
    except pc.CanaryError as error:
        raise SinkError(str(error)) from error
    items = re.split(r"(?m)^(?= {6}- )", steps)
    chosen = []
    for name in AUDIT_STEPS:
        found = [
            i
            for i in items
            if re.search(rf"(?m)^ {{6,8}}(- )?name: {re.escape(name)}$", i)
        ]
        if len(found) != 1:
            raise SinkError(f"the pip-audit check no longer has one {name!r} step")
        chosen.append(found[0].rstrip("\n") + "\n")
    text = "".join(chosen)
    defaults = {**pc._inputs(security), "pip-audit-report": AUDIT_REPORT}

    def value(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in defaults:
            raise SinkError(
                f"the pip-audit check reads input {key!r}, which has no value"
            )
        return json.dumps(defaults[key])

    text = re.sub(r"\$\{\{\s*inputs\.([a-z0-9-]+)\s*\}\}", value, text)
    text = text.replace("${{ github.event_name }}", "nightly")
    text = re.sub(r"\$\{\{\s*github\.event\.[a-z_.]+\s*\}\}", '""', text)
    text = text.replace("${{ github.sha }}", "${{ matrix.revision }}")
    # The audited repository is the matrix one (CORE-432's evidence roots key
    # on it); a nightly has no range, so it audits whatever the roots say.
    text = text.replace("${{ github.repository }}", "${{ matrix.repository }}")
    if text.count(AUDIT_ID) != 1:
        raise SinkError("the pip-audit check's audit step no longer has id pip_audit")
    left = [
        line.strip()
        for line in text.splitlines()
        if not line.lstrip().startswith("#") and AUDIT_LEFT_OVER.search(line)
    ]
    if left:
        raise SinkError(
            "the pip-audit check references what the sink cannot satisfy: "
            + "; ".join(left)
        )
    # A project below the root is audited where it is; unset in Core's own run.
    for step in ("        id: detect\n", AUDIT_ID):
        if text.count(step) != 1:
            raise SinkError(f"the pip-audit check no longer has one {step.strip()!r}")
        text = text.replace(step, step + PROJECT_DIR)
    return (
        "      # --- org-ci.yml's pip-audit check, full lock (generated, not copied) ---\n"
        + text
    )


BIOME_JOB = "biome"
BIOME_MODE_LINE = "          L9_BIOME_MODE: blocking\n"
ORG_CI = Path(".github/workflows/org-ci.yml")


def biome_steps(org_ci: str) -> str:
    """org-ci.yml's `Biome` job, run on the whole tree and advisory.

    The job's own steps after its checkout (the sink's scan already checked
    the repository out at its main head), retargeted like any canary sibling:
    a schedule is not a pull request, so Biome judges the whole tree. Advisory,
    so a finding reaches code scanning and the issue instead of failing the
    night; an infrastructure failure still fails the step.
    """
    pc = _canary()
    workflow = scanner_workflow(org_ci, BIOME_JOB)
    try:
        steps, _, _ = pc._single_job(workflow, "org-ci.yml scanner 'biome'")
        steps = pc._substitute(steps, {}, "org-ci.yml scanner 'biome'")
    except pc.CanaryError as error:
        raise SinkError(str(error)) from error
    # The scanners job's checkout is the sink's own (it checked the
    # repository out at its main head), so the segment is the Biome steps.
    text = steps
    if "        id: biome_scope\n" not in text:
        raise SinkError("org-ci.yml's biome scanner no longer resolves its scope")
    if text.count(BIOME_MODE_LINE) != 1:
        raise SinkError("org-ci.yml's biome job no longer sets L9_BIOME_MODE once")
    text = text.replace(BIOME_MODE_LINE, "          L9_BIOME_MODE: advisory\n")
    name = "      - name: Run Biome check (blocking)\n"
    if text.count(name) != 1:
        raise SinkError("org-ci.yml's biome job no longer names its run step once")
    text = text.replace(
        name, "      - name: Run Biome check (advisory in the nightly sink)\n"
    )
    return (
        "      # --- org-ci.yml's Biome check, whole tree, advisory (generated) ---\n"
        + text.rstrip("\n")
        + "\n"
    )


GITLEAKS_JOB = "gitleaks"
GITLEAKS_STEP = "Secret scan (gitleaks)"
GITLEAKS_SARIF = "${{ runner.temp }}/nightly-sarif/gitleaks.sarif"
# The step's PR-mode settings, each replaced once by its nightly value.
GITLEAKS_NIGHTLY = (
    ("          GITLEAKS_SCOPE: event\n", "          GITLEAKS_SCOPE: history\n"),
    ("          GITLEAKS_TARGET: git\n", "          GITLEAKS_TARGET: dir\n"),
    (
        '          GITLEAKS_FINDINGS_FAIL: "true"\n',
        '          GITLEAKS_FINDINGS_FAIL: "false"\n',
    ),
    ('          GITLEAKS_SARIF: ""\n', f"          GITLEAKS_SARIF: {GITLEAKS_SARIF}\n"),
)


def gitleaks_steps(org_ci: str) -> str:
    """org-ci.yml's `gitleaks` check, run on the whole tree and reported.

    The check's own scan step, verbatim apart from its mode: the whole tree of
    the default branch (``gitleaks dir``; the sink's checkout is shallow, and a
    secret that is still in the code is the one to fix), findings written as
    SARIF for code scanning (``l9-central/gitleaks/``, counted by the ratchet)
    instead of failing the step. A scan that does not complete still fails it.
    """
    pc = _canary()
    workflow = scanner_workflow(org_ci, GITLEAKS_JOB)
    try:
        steps, _, _ = pc._single_job(workflow, "org-ci.yml job 'gitleaks'")
    except pc.CanaryError as error:
        raise SinkError(str(error)) from error
    items = re.split(r"(?m)^(?= {6}- )", steps)
    found = [i for i in items if f"name: {GITLEAKS_STEP}\n" in i]
    if len(found) != 1:
        raise SinkError(f"the gitleaks check no longer has one {GITLEAKS_STEP!r} step")
    text = found[0].rstrip("\n") + "\n"
    for old, new in GITLEAKS_NIGHTLY:
        if text.count(old) != 1:
            raise SinkError(f"the gitleaks step no longer sets {old.strip()!r} once")
        text = text.replace(old, new)
    text = text.replace("${{ github.event_name }}", "nightly")
    text = re.sub(r"\$\{\{\s*github\.event\.[a-z_.]+\s*\}\}", '""', text)
    text = text.replace("${{ github.sha }}", "${{ matrix.revision }}")
    head = f"      - name: {GITLEAKS_STEP}\n"
    if not text.startswith(head) or "        id: gitleaks\n" not in text:
        raise SinkError("the gitleaks step no longer starts with its name and id")
    text = text.replace(head, head + _GUARD_ALONE, 1)
    return (
        "      # --- org-ci.yml's gitleaks check, whole tree, reported (generated) ---\n"
        + text
    )


#: org-ci.yml's no-bytecode and sha-pins checks: (job, step id).
HYGIENE_CHECKS = (("no-bytecode", "no_bytecode"), ("sha-pins", "sha_pins"))


def hygiene_steps(org_ci: str) -> str:
    """org-ci.yml's no-bytecode and sha-pins checks, on every file, reported.

    Each check's own step, verbatim apart from the event (a night has no base,
    so every tracked file is judged) and its mode: findings go to code
    scanning as ``l9-central/<check>/`` (counted) instead of failing the step.
    """
    pc = _canary()
    out = []
    for job, identifier in HYGIENE_CHECKS:
        workflow = scanner_workflow(org_ci, job)
        try:
            steps, _, _ = pc._single_job(workflow, f"org-ci.yml job {job!r}")
        except pc.CanaryError as error:
            raise SinkError(str(error)) from error
        items = re.split(r"(?m)^(?= {6}- )", steps)
        found = [i for i in items if f"        id: {identifier}\n" in i]
        if len(found) != 1:
            raise SinkError(f"the {job} check no longer has one {identifier!r} step")
        text = found[0].rstrip("\n") + "\n"
        for old, new in (
            ('          FINDINGS_FAIL: "true"\n', '          FINDINGS_FAIL: "false"\n'),
            (
                '          SARIF: ""\n',
                f"          SARIF: ${{{{ runner.temp }}}}/nightly-sarif/{job}.sarif\n",
            ),
        ):
            if text.count(old) != 1:
                raise SinkError(f"the {job} step no longer sets {old.strip()!r} once")
            text = text.replace(old, new)
        text = text.replace("${{ github.event_name }}", "nightly")
        text = re.sub(r"\$\{\{\s*github\.event\.[a-z_.]+\s*\}\}", '""', text)
        text = text.replace("${{ github.sha }}", "${{ matrix.revision }}")
        head = re.match(r"      - name: [^\n]+\n", text)
        if head is None or "${{ github." in text or "${{ inputs." in text:
            raise SinkError(f"the {job} step cannot be run nightly as written")
        text = text[: head.end()] + _GUARD_ALONE + text[head.end() :]
        out.append(
            f"      # --- org-ci.yml's {job} check, every file (generated) ---\n" + text
        )
    return "".join(out).rstrip("\n")


CODEQL_JOB = "codeql"
CODEQL_STEPS = ("codeql_scope", "codeql_install", "codeql_analyze")


#: org-ci.yml's CI-CLASS gate on a CodeQL step, with whatever condition follows
#: it (the install and analyze steps also need a language in scope, AGENTS.md
#: §60). A night drops the class gate and keeps the rest.
CODEQL_CLASS_GATE = re.compile(
    r"(?m)^        if: steps\.pr_class\.outputs\.codeql != 'short'"
    r"(?: && (?P<rest>[^\n]+))?\n"
)


def codeql_steps(org_ci: str) -> str:
    """org-ci.yml's CodeQL check, run on the whole default branch.

    The check's own language, install and analyze steps, verbatim apart from
    the event: a night is not a pull request, merge group or push, so there is
    no base and the analyze step runs once, on the whole tree. Its verdict
    step is not run (with no base nothing is new); the SARIF goes to code
    scanning instead, one ``l9-central/codeql-<language>/`` category each.
    """
    pc = _canary()
    blocks = pc.job_blocks(org_ci)
    if CODEQL_JOB not in blocks:
        raise SinkError("org-ci.yml has no `codeql` job to run nightly")
    workflow = "on:\n  workflow_call:\njobs:\n  codeql:\n" + blocks[CODEQL_JOB]
    try:
        steps, _, _ = pc._single_job(workflow, "org-ci.yml job 'codeql'")
    except pc.CanaryError as error:
        raise SinkError(str(error)) from error
    items = re.split(r"(?m)^(?= {6}- )", steps)
    chosen = []
    for identifier in CODEQL_STEPS:
        found = [i for i in items if f"        id: {identifier}\n" in i]
        if len(found) != 1:
            raise SinkError(f"the CodeQL check no longer has one {identifier!r} step")
        text = found[0].rstrip("\n") + "\n"
        # A night has no change to classify (CI-CLASS, AGENTS.md §59): the
        # pull-request short-circuit is dropped and the step always runs.
        gates = CODEQL_CLASS_GATE.findall(text)
        if len(gates) > 1:
            raise SinkError(f"the CodeQL {identifier!r} step repeats its class gate")
        condition = "!cancelled()"
        if gates and gates[0]:
            condition += " && " + gates[0]
        text = CODEQL_CLASS_GATE.sub("", text)
        name = re.match(r"      - name: [^\n]+\n", text)
        if name is None:
            raise SinkError(
                f"the CodeQL {identifier!r} step no longer starts with its name"
            )
        chosen.append(
            text[: name.end()]
            + f"        if: ${{{{ {condition} }}}}\n"
            + text[name.end() :]
        )
    text = "".join(chosen)
    text = text.replace("${{ github.event_name }}", "nightly")
    text = re.sub(r"\$\{\{\s*github\.event\.[a-z_.]+\s*\}\}", '""', text)
    if "${{ github." in text or "${{ inputs." in text:
        raise SinkError("the CodeQL steps read an event value the sink cannot supply")
    return "      # --- org-ci.yml's CodeQL check, whole tree (generated) ---\n" + text


ACTIONLINT_JOB = "actionlint"
ACTIONLINT_STEPS = ("actionlint_scope", "actionlint_install", "actionlint_check")
ACTIONLINT_SARIF = "${{ runner.temp }}/nightly-sarif/actionlint.sarif"
# The check's PR-mode settings, each replaced once by its nightly value.
ACTIONLINT_NIGHTLY = (
    (
        '          ACTIONLINT_FINDINGS_FAIL: "true"\n',
        '          ACTIONLINT_FINDINGS_FAIL: "false"\n',
    ),
    (
        '          ACTIONLINT_SARIF: ""\n',
        f"          ACTIONLINT_SARIF: {ACTIONLINT_SARIF}\n",
    ),
)


def actionlint_steps(org_ci: str) -> str:
    """org-ci.yml's actionlint check, on every workflow, reported.

    The check's own scope, install and run steps, verbatim apart from the
    event (a night has no base, so every workflow is judged) and its mode:
    findings are written as SARIF (``l9-central/actionlint/``, counted)
    instead of failing the step. A run that does not complete still fails it.
    """
    pc = _canary()
    workflow = scanner_workflow(org_ci, ACTIONLINT_JOB)
    try:
        steps, _, _ = pc._single_job(workflow, "org-ci.yml job 'actionlint'")
    except pc.CanaryError as error:
        raise SinkError(str(error)) from error
    items = re.split(r"(?m)^(?= {6}- )", steps)
    chosen = []
    for identifier in ACTIONLINT_STEPS:
        found = [i for i in items if f"        id: {identifier}\n" in i]
        if len(found) != 1:
            raise SinkError(
                f"the actionlint check no longer has one {identifier!r} step"
            )
        chosen.append(found[0].rstrip("\n") + "\n")
    text = "".join(chosen)
    # Run whatever an earlier, unrelated step concluded (as the other
    # inlined checks do): a skipped check would drop its category tonight.
    gate = "        if: steps.actionlint_scope.outputs.applies == 'true'\n"
    if text.count(gate) != 2:
        raise SinkError("the actionlint steps no longer gate on their scope twice")
    text = text.replace(
        gate,
        "        if: ${{ !cancelled() && steps.actionlint_scope.outputs.applies == 'true' }}\n",
    )
    scope = "        id: actionlint_scope\n"
    text = text.replace(scope, _GUARD_ALONE + scope, 1)
    for old, new in ACTIONLINT_NIGHTLY:
        if text.count(old) != 1:
            raise SinkError(f"the actionlint step no longer sets {old.strip()!r} once")
        text = text.replace(old, new)
    text = text.replace("${{ github.event_name }}", "nightly")
    text = re.sub(r"\$\{\{\s*github\.event\.[a-z_.]+\s*\}\}", '""', text)
    text = text.replace("${{ github.sha }}", "${{ matrix.revision }}")
    if "${{ github." in text or "${{ inputs." in text:
        raise SinkError(
            "the actionlint steps read an event value the sink cannot supply"
        )
    return (
        "      # --- org-ci.yml's actionlint check, every workflow (generated) ---\n"
        + text
    )


#: CICV-A2: the shadow evaluation job, appended after the sink job. It reads the
#: same run's observation artifacts, never the network; it is advisory and is
#: never part of the sink's verdict (tools/nightly_shadow.py).
#: The tool pins are not literals here. They are read from the shadow job of
#: nightly-full-suite.yml, which the binding engine moves (.l9/bindings.yaml
#: workflow-env bindings `shadow-assurance` / `shadow-harness`, together with
#: the rendered copy in nightly-sink.yml), so no second copy can go stale.
FULL_SUITE = Path(".github/workflows/nightly-full-suite.yml")
SHADOW_PIN_KEYS = ("L9_ASSURANCE_RELEASE", "L9_HARNESS_PIN")
#: The SDK the shadow projects receipts with. The sink's own shadow job reads
#: observations its legs already projected, so it carries no copy.
SHADOW_SDK_KEY = "L9_SHADOW_SDK_REVISION"
_JOB_START = re.compile(r"^ {2}(?P<name>[A-Za-z_][\w-]*):\s*$")
_SHADOW_PIN = re.compile(
    r"^ {6}(?P<key>L9_ASSURANCE_RELEASE|L9_HARNESS_PIN|L9_SHADOW_SDK_REVISION): "
    r"(?P<sha>[0-9a-f]{40})\s*$"
)


def shadow_pins(text: str) -> tuple[str, str]:
    """(assurance, harness) from the ``shadow`` job env of nightly-full-suite.yml."""
    assurance, harness = _shadow_job_pins(text, SHADOW_PIN_KEYS)
    return assurance, harness


def _shadow_job_pins(text: str, keys: Sequence[str]) -> list[str]:
    """Each of ``keys`` from the ``shadow`` job env, in order.

    Each key must be set exactly once in that job, to a full 40-hex SHA;
    anything else is a SinkError, never a default.
    """
    found: dict[str, list[str]] = {key: [] for key in keys}
    job: str | None = None
    for line in text.splitlines():
        start = _JOB_START.match(line)
        if start is not None:
            job = start.group("name")
            continue
        if line and not line.startswith(" "):
            job = None
        pin = _SHADOW_PIN.match(line) if job == "shadow" else None
        if pin is not None and pin.group("key") in found:
            found[pin.group("key")].append(pin.group("sha"))
    bad = [key for key, values in found.items() if len(values) != 1]
    if bad:
        raise SinkError(
            f"{FULL_SUITE} job shadow must set each of {', '.join(bad)} exactly "
            "once to a full 40-hex SHA"
        )
    return [found[key][0] for key in keys]


def _full_suite(root: Path) -> str:
    try:
        return (root / FULL_SUITE).read_text(encoding="utf-8")
    except OSError as error:
        raise SinkError(f"{FULL_SUITE} is not readable: {error}") from error


def read_shadow_pins(root: Path = ROOT) -> tuple[str, str]:
    return shadow_pins(_full_suite(root))


def read_shadow_sdk(root: Path = ROOT) -> str:
    """The SDK revision the shadow projects receipts with."""
    return _shadow_job_pins(_full_suite(root), (SHADOW_SDK_KEY,))[0]


SHADOW = """
  # CICV-A2 (docs/campaigns/ci-convergence-2026-12-13/lanes/CICV-A-CORE.md):
  # independent shadow evaluation of the observations this run's legs already
  # uploaded. It downloads them from this run (no token, no new schedule, no
  # scan) and runs the released evaluator and Harness, both pinned by full SHA,
  # through tools/nightly_shadow.py. Advisory only: it is never part of the
  # sink's verdict and never a required check; it is red only when an input is
  # unreadable or a tool malfunctions.
  shadow:
    name: Shadow evaluation (advisory)
    needs: [plan, sink]
    if: always() && needs.plan.outputs.matrix != ''
    runs-on: ubuntu-24.04
    timeout-minutes: 30
    permissions:
      contents: read
    env:
      L9_ASSURANCE_RELEASE: @@ASSURANCE@@
      L9_HARNESS_PIN: @@HARNESS@@
    steps:
      - uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4.2.0
        with:
          repository: Quantum-L9/l9-ci-core
          ref: ${{ job.workflow_sha }}
          persist-credentials: false
      - name: Check out the released evaluator
        uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4.2.0
        with:
          repository: Quantum-L9/l9-assurance
          ref: ${{ env.L9_ASSURANCE_RELEASE }}
          path: .l9-shadow/assurance
          persist-credentials: false
      - name: Check out Harness
        uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4.2.0
        with:
          repository: Quantum-L9/l9-harness
          ref: ${{ env.L9_HARNESS_PIN }}
          path: .l9-shadow/harness
          persist-credentials: false
      - id: python
        uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0
        with:
          python-version: "3.12.14"
      - id: tools
        name: Install the pinned evaluator and Harness
        env:
          PYTHON: ${{ steps.python.outputs.python-path }}
        run: |
          set -euo pipefail
          for pin in "assurance:${L9_ASSURANCE_RELEASE}" "harness:${L9_HARNESS_PIN}"; do
            dir=".l9-shadow/${pin%%:*}"
            test "$(git -C "${dir}" rev-parse HEAD)" = "${pin#*:}"
          done
          "${PYTHON}" -m pip install --quiet --disable-pip-version-check --only-binary :all: "uv==0.13.8"
          # The evaluator's own lock (uv.lock), no source builds, the project
          # itself run from its source tree: nothing is resolved here.
          "${PYTHON}" -m uv sync --locked --no-build --no-dev --no-install-project \\
            --python "${PYTHON}" --project .l9-shadow/assurance
          bin="${RUNNER_TEMP}/l9-shadow-bin"
          mkdir -p "${bin}"
          root="${GITHUB_WORKSPACE}/.l9-shadow"
          printf '#!/bin/sh\\nPYTHONPATH=%s/assurance/src exec %s/assurance/.venv/bin/python -m l9_assurance "$@"\\n' "${root}" "${root}" > "${bin}/l9-assurance"
          # Harness declares no dependencies.
          printf '#!/bin/sh\\nPYTHONPATH=%s/harness/src exec %s -m l9_harness "$@"\\n' "${root}" "${PYTHON}" > "${bin}/l9-harness"
          chmod +x "${bin}/l9-assurance" "${bin}/l9-harness"
          echo "bin=${bin}" >> "${GITHUB_OUTPUT}"
          echo "- Shadow tools: l9-assurance \\`${L9_ASSURANCE_RELEASE}\\`, l9-harness \\`${L9_HARNESS_PIN}\\`" >> "${GITHUB_STEP_SUMMARY}"
      - name: Download this run's observations
        uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        with:
          pattern: l9-assurance-observations-shadow-nightly-*-${{ github.run_attempt }}
          path: ${{ runner.temp }}/l9-shadow-artifacts
      - name: Evaluate in shadow (never the sink verdict)
        env:
          MATRIX: ${{ needs.plan.outputs.matrix }}
          SINK_RESULT: ${{ needs.sink.result }}
          BIN: ${{ steps.tools.outputs.bin }}
        run: |
          set -euo pipefail
          printf '%s' "${MATRIX}" > "${RUNNER_TEMP}/l9-shadow-plan.json"
          mkdir -p "${RUNNER_TEMP}/l9-shadow-artifacts"
          python3 -I tools/nightly_shadow.py \\
            --plan "${RUNNER_TEMP}/l9-shadow-plan.json" \\
            --artifacts "${RUNNER_TEMP}/l9-shadow-artifacts" \\
            --attempt "${GITHUB_RUN_ATTEMPT}" \\
            --assurance "${BIN}/l9-assurance" \\
            --harness "${BIN}/l9-harness" \\
            --output "${RUNNER_TEMP}/l9-shadow" \\
            --sink-result "${SINK_RESULT}" \\
            --summary "${GITHUB_STEP_SUMMARY}"
      - name: Upload the shadow evaluation
        if: always()
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: l9-nightly-shadow-${{ github.run_id }}-${{ github.run_attempt }}
          path: ${{ runner.temp }}/l9-shadow/
          if-no-files-found: ignore
          retention-days: 30
"""


def render_workflow(scan: str, org_ci: str, pins: tuple[str, str] | None = None) -> str:
    """nightly-sink.yml; ``pins`` default to nightly-full-suite.yml's shadow pins."""
    assurance, harness = pins if pins is not None else read_shadow_pins()
    steps = sink_steps(scan)
    biome = biome_steps(org_ci)
    gitleaks = gitleaks_steps(org_ci)
    hygiene = hygiene_steps(org_ci)
    codeql = codeql_steps(org_ci)
    actionlint = actionlint_steps(org_ci)
    audit = audit_steps(pip_audit_workflow(org_ci))
    digest = hashlib.sha256(
        (steps + biome + gitleaks + hygiene + codeql + actionlint + audit).encode(
            "utf-8"
        )
    ).hexdigest()
    header = HEADER.replace("@@DIGEST@@", digest).replace("@@TIMEOUT@@", str(TIMEOUT))
    sink = (
        SINK.replace("@@MATRIX_ID@@", MATRIX_ID)
        .replace("@@BIOME@@\n", biome + "\n")
        .replace("@@GITLEAKS@@\n", gitleaks + "\n")
        .replace("@@HYGIENE@@\n", hygiene + "\n")
        .replace("@@CODEQL@@\n", codeql + "\n")
        .replace("@@ACTIONLINT@@\n", actionlint + "\n")
        .replace("@@AUDIT@@\n", audit + "\n")
    )
    shadow = SHADOW.replace("@@ASSURANCE@@", assurance).replace("@@HARNESS@@", harness)
    leg = target_visibility.LEG_STEP + target_visibility.gate(steps + "\n" + sink)
    audit_job = target_visibility.run_audit_job(
        ["plan", "unresolved", "sink", "shadow"]
    )
    return header + leg + shadow + audit_job


#: Stands for a repository whose name must not reach a public log.
NOT_NAMED = "a repository that is not named here"


def plan_matrix(root: Path, only: str, env: Mapping[str, str]) -> dict[str, Any]:
    """Each declared repository's main head; ``only`` narrows it to one.

    Strict: any repository whose head cannot be resolved is an error. The
    ``plan`` command uses :func:`plan_nightly` instead, which plans every
    resolvable repository and names the rest.
    """
    matrix, unresolved = plan_nightly(root, only, env)
    if unresolved:
        raise SinkError("; ".join(u["error"] for u in unresolved))
    return matrix


def nightly_entries(root: Path, only: str) -> list[dict[str, Any]]:
    """The declared repositories that run nightly; ``only`` narrows it to one.

    The one reading of the nightly set: the sink's plan and
    ``tools/pr_failure_harvest.py`` both take it from here, and both pass it
    through ``target_visibility.select`` before they read or name a repository.
    """
    pc = _canary()
    try:
        entries: list[dict[str, Any]] = pc.load_declaration(root)
    except pc.CanaryError as error:
        raise SinkError(str(error)) from error
    # A canary-only entry ("nightly": false) is judged on Core pull requests
    # but not scanned nightly: the sink writes code scanning and an issue there.
    # A nightly-only entry ("canary": false) is scanned here like any other:
    # only the promotion canary leaves it out.
    if only:
        entries = [e for e in entries if e["repository"].lower() == only.lower()]
        if not entries:
            # Not named: the log is public and the name may be a private one.
            raise SinkError(
                f"the requested repository is not declared in {pc.DECLARATION}"
            )
        if not entries[0]["nightly"]:
            raise SinkError(
                "the requested repository is canary-only (nightly: false) in "
                f"{pc.DECLARATION}"
            )
    return [e for e in entries if e["nightly"]]


def plan_nightly(
    root: Path, only: str, env: Mapping[str, str]
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """The matrix of every resolvable leg, and each leg that did not resolve.

    One repository whose head cannot be read (a transient token or permission
    state, 2026-12-11) must not take every other repository's nightly scan and
    suite with it. It is never dropped silently either: each one is returned
    by name with its error, and the workflow fails the run on it.

    On a public host only targets proven public are planned (AGENTS.md §111).
    The rest are counted, never named; one that is declared public and could
    not be proven so is a miss like any other, so the run fails on it.
    """
    pc = _canary()
    chosen = target_visibility.select(
        nightly_entries(root, only),
        target_visibility.from_env(env, "L9_CANARY_TOKEN"),
    )
    include = []
    unresolved = []
    if chosen.omitted:
        print(f"nightly plan: {chosen.notice()}")
    if chosen.unproven:
        unresolved.append({"repository": NOT_NAMED, "error": chosen.problem()})
    for entry in chosen.kept:
        try:
            leg = pc.resolve(entry, dict(env))
        except pc.CanaryError as error:
            unresolved.append({"repository": entry["repository"], "error": str(error)})
            continue
        leg["name"] = leg["repository"].split("/", 1)[1]
        include.append(leg)
    return {"include": include}, unresolved


# --- command line ---------------------------------------------------------------


def _checked(args: argparse.Namespace) -> None:
    if not REPOSITORY.match(args.repository):
        raise SinkError(f"invalid repository {args.repository!r}")
    if not SHA.match(args.commit):
        raise SinkError("commit must be a 40-character lowercase SHA")
    if not re.fullmatch(r"refs/heads/[A-Za-z0-9._/-]+", args.ref):
        raise SinkError(f"invalid ref {args.ref!r}")


def _transport(repository: str) -> Transport:
    token = os.environ.get(TOKEN_ENV, "")
    if not token:
        raise SinkError(f"{TOKEN_ENV} is not set")
    return nightly_apply.http_transport(token, f"/repos/{repository}/")


def _cmd_publish(args: argparse.Namespace) -> int:
    _checked(args)
    files = {}
    for path in sorted(Path(args.sarif_dir).glob("*.sarif")):
        files[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    if not files:
        raise SinkError(f"no SARIF files in {args.sarif_dir}")
    tracked = tracked_files(Path(args.workspace))
    transport = _transport(args.repository)
    files, not_run = skip_default_setup_codeql(transport, args.repository, files)
    _summarise(not_run)
    try:
        alerts = open_alerts(transport, args.repository)
    except NoAnalysis:
        # A repository's first night. Only here, before the upload: afterwards the same
        # answer would mean that the upload did not arrive, and it fails.
        alerts = {}
        _summarise([FIRST_UPLOAD.format(repository=args.repository)])
    # No authoritative per-repository inventory names every scanner the sink
    # could run, so no category is retired: retirement needs positive removal
    # evidence, and an empty inventory is unknown evidence (L9-UNKNOWN-001).
    # Every preserved category is named, one NOT_RETIRED line each.
    retire = retired(alerts, files)
    if not_run:
        # A skipped CodeQL category is not gone: its alerts stay as they are.
        retire = {k: v for k, v in retire.items() if not k.startswith(CODEQL_PREFIX)}
    preserved = sorted(set(_open_categories(alerts)) - set(files) - set(retire))
    if preserved:
        _summarise(
            [
                NOT_RETIRED.format(repository=args.repository, name=name)
                for name in preserved
            ]
        )
    results = publish(
        transport,
        args.repository,
        args.commit,
        args.ref,
        {**files, **retire},
        tracked=tracked,
    )
    if args.dropped_file:
        Path(args.dropped_file).write_text(
            json.dumps({r["name"]: r["dropped"] for r in results}, sort_keys=True),
            encoding="utf-8",
        )
    print(
        json.dumps(
            {
                "repository": args.repository,
                "uploads": results,
                "retired": sorted(retire),
            }
        )
    )
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    _checked(args)
    today = datetime.now(timezone.utc).date()
    if not args.ledger:
        raise SinkError("no finding-waiver ledger: the scan's governance gave none")
    ledger = load_ledger(Path(args.ledger), args.repository, today)
    bundles = {}
    for path in sorted(Path(args.bundle_dir).glob("*.json")):
        bundles[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    if not bundles:
        raise SinkError(f"no finding bundles in {args.bundle_dir}")
    audit = dependency_audit(
        args.python_project,
        args.pip_audit_outcome,
        args.pip_audit_packages,
        Path(args.pip_audit_report),
        Path(args.lock_dir, args.project_dir),
    )
    print(
        f"pip-audit: {audit['status']}, {audit['packages']} packages, "
        f"{len(audit['vulns'])} known vulnerabilities"
    )
    result = report(
        _transport(args.repository),
        args.repository,
        args.commit,
        args.ref,
        args.creator,
        ledger,
        bundles,
        today.isoformat(),
        args.run_url,
        audit,
        _dropped_counts(args.dropped_file),
        # --lock-dir is the scanned checkout (the workflow passes
        # GITHUB_WORKSPACE): the spans the ratchet identities read.
        source_root=Path(args.lock_dir),
        inherited=args.inherited_creator,
    )
    print(json.dumps({"repository": args.repository, **result}))
    if result["ratchet"] == "fail":
        print(
            "::error::ratchet failed: a tool's open count rose, or the "
            "dependency audit is incomplete, and the central finding-waiver "
            f"ledger does not cover it (issue #{result['issue']})"
        )
        return 1
    return 0


def _dropped_counts(path: str) -> dict[str, int] | None:
    """The publish step's per-category untracked counts, when it wrote them."""
    if not path:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SinkError(f"cannot read the dropped counts {path}: {error}") from None
    if not isinstance(data, dict) or not all(
        isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0
        for k, v in data.items()
    ):
        raise SinkError(f"{path} is not a {{category: count}} object")
    return data


def _cmd_render(args: argparse.Namespace) -> int:
    scan = (ROOT / SCAN).read_text(encoding="utf-8")
    org_ci = (ROOT / ORG_CI).read_text(encoding="utf-8")
    rendered = render_workflow(scan, org_ci)
    target = ROOT / WORKFLOW
    if args.check:
        current = target.read_text(encoding="utf-8") if target.is_file() else ""
        if current != rendered:
            print(
                f"::error::{WORKFLOW} is stale: run python3 tools/nightly_sink.py render"
            )
            return 1
        print(f"{WORKFLOW} is current")
        return 0
    target.write_text(rendered, encoding="utf-8")
    print(f"wrote {WORKFLOW}")
    return 0


def own_matrix(entry: Mapping[str, Any]) -> dict[str, Any]:
    """The one leg of a repository that runs this on itself (AGENTS.md §113)."""
    repository = str(entry["repository"])
    slug = re.sub(r"[^a-z0-9]+", "-", repository.lower()).strip("-")
    keys = ("repository", "branch", "private", "revision")
    leg = {key: entry[key] for key in keys}
    return {"include": [{**leg, "slug": slug, "name": repository.split("/", 1)[1]}]}


def _cmd_plan(args: argparse.Namespace) -> int:
    """Write ``matrix`` (empty when no leg resolved) and ``unresolved``.

    ``unresolved`` is a JSON list of ``{repository, error}``, empty string when
    every leg resolved. The step itself succeeds so the resolvable legs run;
    the workflow's ``unresolved`` job fails the run naming each repository.
    """
    del args
    try:
        own = target_visibility.own_target(os.environ, "L9_CANARY_TOKEN")
    except target_visibility.VisibilityError as error:
        raise SinkError(str(error)) from error
    unresolved: list[dict[str, str]] = []
    if own is not None:
        matrix = own_matrix(own)
    else:
        matrix, unresolved = plan_nightly(
            ROOT, os.environ.get("L9_NIGHTLY_REPOSITORY", "").strip(), os.environ
        )
    for leg in matrix["include"]:
        print(f"{leg['repository']}@{leg['revision']}")
    for miss in unresolved:
        print(f"::error::nightly sink: {miss['error']}", file=sys.stderr)
    lines = (
        "matrix="
        + (json.dumps(matrix, separators=(",", ":")) if matrix["include"] else "")
        + "\n"
        + "unresolved="
        + (json.dumps(unresolved, separators=(",", ":")) if unresolved else "")
        + "\n"
    )
    target = os.environ.get("GITHUB_OUTPUT", "")
    if target:
        with open(target, "a", encoding="utf-8") as stream:
            stream.write(lines)
    else:
        sys.stdout.write(lines)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("render").add_argument("--check", action="store_true")
    sub.add_parser("plan")
    for name in ("publish", "report"):
        command = sub.add_parser(name)
        command.add_argument("--repository", required=True)
        command.add_argument("--commit", required=True)
        command.add_argument("--ref", default="refs/heads/main")
    sub.choices["publish"].add_argument("--sarif-dir", required=True)
    sub.choices["publish"].add_argument("--workspace", required=True)
    for name in ("publish", "report"):
        sub.choices[name].add_argument("--dropped-file", default="")
    sub.choices["report"].add_argument("--creator", required=True)
    sub.choices["report"].add_argument("--inherited-creator", default="")
    sub.choices["report"].add_argument("--project-dir", default=".")
    sub.choices["report"].add_argument("--ledger", required=True)
    sub.choices["report"].add_argument("--bundle-dir", required=True)
    for flag in (
        "--python-project",
        "--pip-audit-outcome",
        "--pip-audit-packages",
        "--pip-audit-report",
        "--lock-dir",
    ):
        sub.choices["report"].add_argument(flag, required=True)
    sub.choices["report"].add_argument("--run-url", default="")
    args = parser.parse_args(argv)
    try:
        handler = {
            "publish": _cmd_publish,
            "report": _cmd_report,
            "render": _cmd_render,
            "plan": _cmd_plan,
        }[args.command]
        return handler(args)
    except SinkError as error:
        print(f"::error::nightly sink: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Reuse a verified base CodeQL result (CODEQL-BASE-REUSE).

org-ci.yml's ``codeql`` job analyses the evaluated revision and the event's
base, and judges only what the base does not have. The base half is the same
work on every push of a pull request whose base has not moved. This module lets
the job reuse a base SARIF that an earlier run of the *same required workflow*
produced, and only when every link of its provenance verifies; anything else
analyses the base in full. It never changes which results gate: a reused file
is the earlier run's SARIF, byte for byte, and the judge step is unchanged.

Threat model (docs/campaigns/ci-core-analyze-01/lanes/CODEQL-BASE-REUSE.md):
pull-request code runs in the same run (the ``analyze`` job's make phases), can
use that job's Actions runtime token to upload artifacts, and can add workflows
of its own. So neither an Actions cache nor an artifact name proves anything.
A base result is reused only when all of these hold:

1. the artifact's run has the same ``workflow_id`` as this run, an event in
   ``SOURCE_EVENTS``, and this repository as its head repository (no fork);
2. that run has exactly one job named ``CodeQL``, of that run, which concluded
   ``success``, and its base-analysis step concluded ``success``;
3. that job's own log (fetched by job id) carries, at the start of a line,
   exactly one ``L9-CODEQL-BASE v1`` line for the key, naming that run's id and
   head sha (a commit cannot contain its own hash and a run id does not exist
   before the run, so repository content the job reads cannot forge the line);
4. the artifact's member for the key hashes to the logged sha256 and is a SARIF
   document.

The key binds the base sha, the CodeQL bundle version and checksum (read from
org-ci.yml at the workflow's own revision), the language, the query suite, and
org-ci.yml's git blob sha (``git hash-object`` of the exact bytes read).

Every input is the environment, never argv, and every file is a fixed name
under ``RUNNER_TEMP`` (as ``tools/pr_class.py`` does):

    codeql_base_reuse.py fetch   # L9_CODEQL_BASE, L9_CODEQL_LANGUAGES,
                                 # L9_CODEQL_VERSION
    codeql_base_reuse.py stage   # L9_CODEQL_BASE, L9_CODEQL_LANGUAGES,
                                 # L9_CODEQL_SKIP

``fetch`` never fails: any error reuses nothing and the base is analysed.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from functools import cache
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

SCHEMA = 2
# ---- KILL SWITCH ----------------------------------------------------------------
# The reuse step's env sets this; any value but "on" reuses nothing anywhere:
# every run reports "base: analysed". One line in org-ci.yml turns reuse off.
KILL_SWITCH_ENV = "L9_CODEQL_BASE_REUSE"
MARKER = "L9-CODEQL-BASE v1"
# ---- ACCEPTED SOURCE EVENTS (master ruling BASE-REUSE-SOURCE = A, 2026-12-02) ----
# The events whose runs of the required workflow may supply a base result.
# Narrowing this set is the one-line change that ends reuse from an event.
SOURCE_EVENTS = frozenset({"pull_request", "merge_group", "workflow_dispatch"})
# The source CodeQL job's base-analysis step, which must have concluded success.
BASE_STEP_NAME = "Analyze with CodeQL (security-extended)"
ARTIFACT_PREFIX = "l9-codeql-base-"
JOB_NAME = "CodeQL"
SUITE = "codeql/{language}-queries:codeql-suites/{language}-security-extended.qls"
#: Candidate runs examined per base; older ones are not worth the API calls.
MAX_CANDIDATES = 5
MAX_LOG_BYTES = 64 * 1024 * 1024
MAX_ZIP_BYTES = 64 * 1024 * 1024
#: A SARIF member is never read past this, whatever the archive claims.
MAX_MEMBER_BYTES = 64 * 1024 * 1024
#: Every way reading a member can fail: absent (KeyError), bad CRC or header
#: (BadZipFile), a corrupt deflate stream (zlib.error), an encrypted member
#: (RuntimeError), an unsupported method (NotImplementedError), truncation
#: (EOFError, OSError). Each rejects that member, or that candidate.
MEMBER_ERRORS = (
    KeyError,
    zipfile.BadZipFile,
    zlib.error,
    RuntimeError,
    NotImplementedError,
    EOFError,
    OSError,
    ValueError,
)
TIMEOUT_S = 30
#: The languages org-ci's scope step can name; a path component is one of these.
LANGUAGES = frozenset(
    {"actions", "python", "javascript", "ruby", "java", "csharp", "rust"}
)
# Fixed file names under RUNNER_TEMP (no path ever comes from an argument).
CORE_DIR = "l9-ci-core-codeql-reuse"
WORKFLOW_PATH = ".github/workflows/org-ci.yml"
RESULTS_DIR = "codeql-results"
RECORD_FILE = "codeql-base-reused"
STAGE_DIR = "codeql-base-stage"
LINES_FILE = "codeql-base-lines"
SHA = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
# A runner log line: an ISO timestamp, one space, then the step's own output.
LINE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T[0-9:.]+Z "
    + re.escape(MARKER)
    + r" key=([0-9a-f]{64}) sha256=([0-9a-f]{64}) run=(\d+) head=([0-9a-f]{40})$"
)


class ReuseError(Exception):
    """A link of the provenance did not verify; the base is analysed."""


# --------------------------------------------------------------------------- key


def _job_lines(workflow: str, name: str) -> list[str]:
    """The lines of one top-level job of org-ci.yml (two-space-indented key)."""
    lines = workflow.splitlines()
    try:
        start = lines.index(f"  {name}:") + 1
    except ValueError as error:
        raise ReuseError(f"org-ci.yml has no {name} job") from error
    end = start
    while end < len(lines):
        line = lines[end]
        if line.startswith("  ") and not line.startswith("   ") and line.endswith(":"):
            break
        end += 1
    return lines[start:end]


def _step_block(workflow: str, identifier: str) -> str:
    """The text of the org-ci.yml codeql job step with this id."""
    steps: list[list[str]] = []
    for line in _job_lines(workflow, "codeql"):
        if line.startswith("      - "):
            steps.append([])
        if steps:
            steps[-1].append(line)
    wanted = f"        id: {identifier}"
    found = [s for s in steps if wanted in s]
    if len(found) != 1:
        raise ReuseError(f"the codeql job has no single {identifier!r} step")
    return "\n".join(found[0]) + "\n"


def language_of(value: str) -> str:
    """``value`` as one of the known CodeQL languages, else refuse."""
    for language in sorted(LANGUAGES):
        if value == language:
            return language
    raise ReuseError(f"not a CodeQL language: {value!r}")


def bundle(workflow: str) -> tuple[str, str]:
    """The pinned CodeQL bundle version and sha256 from the install step."""
    text = _step_block(workflow, "codeql_install")
    version = re.findall(r'CODEQL_VERSION="(\d+\.\d+\.\d+)"', text)
    checksum = re.findall(r'CODEQL_SHA256="([0-9a-f]{64})"', text)
    if len(version) != 1 or len(checksum) != 1:
        raise ReuseError(
            "the install step does not pin one bundle version and checksum"
        )
    return version[0], checksum[0]


def blob_sha(data: bytes) -> str:
    """The git blob sha git computes for these exact bytes."""
    try:
        completed = subprocess.run(
            ["git", "hash-object", "--stdin"],
            input=data,
            capture_output=True,
            check=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ReuseError(f"git cannot name the blob: {error}") from error
    blob = completed.stdout.decode("ascii", "replace").strip()
    if not SHA.match(blob):
        raise ReuseError("git returned no blob sha")
    return blob


def workflow_blob(workflow: str) -> str:
    """org-ci.yml's git blob sha."""
    return blob_sha(workflow.encode("utf-8"))


@cache
def tool_blob() -> str:
    """This module's own git blob sha. It imports only the standard library, so
    this binds all of the code that stages and verifies a result: a change to
    either invalidates every result an older version published."""
    return blob_sha(Path(__file__).read_bytes())


def key(workflow: str, base: str, language: str) -> str:
    """The reuse key: base, bundle version and checksum, language, suite, and the
    blob shas of org-ci.yml and of this tool."""
    if not SHA.match(base):
        raise ReuseError("the base is not a full commit sha")
    language = language_of(language)
    version, checksum = bundle(workflow)
    document = {
        "schema": SCHEMA,
        "base": base,
        "bundle_version": version,
        "bundle_sha256": checksum,
        "language": language,
        "suite": SUITE.format(language=language),
        "workflow_blob": workflow_blob(workflow),
        "tool_blob": tool_blob(),
    }
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def artifact_name(base: str) -> str:
    return f"{ARTIFACT_PREFIX}{base}"


# --------------------------------------------------------------------------- transport


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        return None


class Api:
    """GitHub REST over urllib. Redirects are followed by hand, without the token."""

    def __init__(self, url: str, repository: str, token: str) -> None:
        self.url = url.rstrip("/")
        self.repository = repository
        self.token = token
        self._opener = urllib.request.build_opener(_NoRedirect)

    def _open(self, url: str, headers: Mapping[str, str], limit: int) -> bytes:
        request = urllib.request.Request(url, headers=dict(headers))
        try:
            with self._opener.open(request, timeout=TIMEOUT_S) as response:
                data = response.read(limit + 1)
        except urllib.error.HTTPError as error:
            if error.code in (301, 302, 303, 307, 308):
                location = error.headers.get("Location", "")
                if not location.startswith("https://"):
                    raise ReuseError("a redirect left HTTPS") from error
                # The signed download URL needs no credential: never forward it.
                return self._open(location, {}, limit)
            raise ReuseError(f"GitHub API {error.code} for {url}") from error
        except OSError as error:  # URLError and TimeoutError are OSErrors
            raise ReuseError(f"GitHub API unreachable: {error}") from error
        if len(data) > limit:
            raise ReuseError(f"response over {limit} bytes: {url}")
        return data

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def json(self, path: str) -> Any:  # noqa: ANN401
        data = self._open(
            f"{self.url}/repos/{self.repository}/{path}", self._headers(), 8 << 20
        )
        try:
            return json.loads(data)
        except ValueError as error:
            raise ReuseError(f"GitHub API returned no JSON for {path}") from error

    def raw(self, path: str, limit: int) -> bytes:
        return self._open(
            f"{self.url}/repos/{self.repository}/{path}", self._headers(), limit
        )


# --------------------------------------------------------------------------- verification


def logged_digests(log: str, run_id: int, head: str) -> dict[str, set[str]]:
    """key -> sha256 values the job's own marker lines bind for this run and head."""
    found: dict[str, set[str]] = {}
    for line in log.splitlines():
        match = LINE.match(line.rstrip("\r"))
        if match is None:
            continue
        line_key, digest, line_run, line_head = match.groups()
        if int(line_run) != run_id or line_head != head:
            continue
        found.setdefault(line_key, set()).add(digest)
    return found


def is_sarif(data: bytes) -> bool:
    try:
        document = json.loads(data)
    except ValueError:
        return False
    return (
        isinstance(document, dict)
        and isinstance(document.get("runs"), list)
        and len(document["runs"]) == 1
        and isinstance(document["runs"][0], dict)
        and isinstance(document["runs"][0].get("results", []), list)
    )


def _source_codeql_job(api: Api, run_id: int, workflow_id: int) -> tuple[str, int]:
    """(head sha, CodeQL job id) of a run that may supply a base result."""
    run = api.json(f"actions/runs/{run_id}")
    if int(run.get("workflow_id", -1)) != workflow_id:
        raise ReuseError(f"run {run_id} is not this required workflow")
    if run.get("event") not in SOURCE_EVENTS:
        raise ReuseError(
            f"run {run_id} event {run.get('event')!r} is not a source event"
        )
    head_repository = str((run.get("head_repository") or {}).get("full_name") or "")
    if head_repository.lower() != api.repository.lower():
        raise ReuseError(
            f"run {run_id} head repository {head_repository!r} is not this one"
        )
    head = str(run.get("head_sha", ""))
    if not SHA.match(head):
        raise ReuseError(f"run {run_id} has no head sha")
    path = f"actions/runs/{run_id}/jobs?filter=latest&per_page=100"
    named = [j for j in api.json(path).get("jobs", []) if j.get("name") == JOB_NAME]
    if len(named) != 1 or named[0].get("conclusion") != "success":
        raise ReuseError(f"run {run_id} has no single successful {JOB_NAME} job")
    job = named[0]
    if int(job.get("run_id", run_id)) != run_id:
        raise ReuseError(f"the {JOB_NAME} job is not of run {run_id}")
    base_steps = [s for s in job.get("steps") or [] if s.get("name") == BASE_STEP_NAME]
    if len(base_steps) != 1 or base_steps[0].get("conclusion") != "success":
        raise ReuseError(f"run {run_id}: the base-analysis step did not succeed")
    return head, int(job["id"])


def read_member(members: zipfile.ZipFile, name: str) -> bytes:
    """One member's bytes, refused before reading when its stated sizes are
    implausible and after reading when the bytes do not match them."""
    info = members.getinfo(name)
    if info.file_size > MAX_MEMBER_BYTES:
        raise ReuseError(f"{name}: states {info.file_size} bytes, over the bound")
    if (
        info.compress_type == zipfile.ZIP_STORED
        and info.compress_size != info.file_size
    ):
        raise ReuseError(f"{name}: stored member with unequal sizes")
    with members.open(info) as stream:
        data = stream.read(MAX_MEMBER_BYTES + 1)
    if len(data) != info.file_size:
        raise ReuseError(f"{name}: {len(data)} bytes read, {info.file_size} stated")
    return data


def _proven(
    members: zipfile.ZipFile, digests: Mapping[str, set[str]], wanted: Mapping[str, str]
) -> dict[str, bytes]:
    """language -> SARIF bytes whose member hashes to the one logged digest."""
    proven: dict[str, bytes] = {}
    for language, wanted_key in wanted.items():
        logged = digests.get(wanted_key, set())
        if len(logged) != 1:
            continue  # unlogged, or two digests for one key: doubt
        try:
            data = read_member(members, f"{wanted_key}.sarif")
        except (ReuseError, *MEMBER_ERRORS):
            continue
        if hashlib.sha256(data).hexdigest() == next(iter(logged)) and is_sarif(data):
            proven[language] = data
    return proven


def verify_candidate(
    api: Api, artifact: Mapping[str, Any], workflow_id: int, wanted: Mapping[str, str]
) -> dict[str, bytes]:
    """language -> SARIF bytes for every wanted key this artifact proves."""
    if artifact.get("expired"):
        raise ReuseError("artifact expired")
    run_id = int(artifact.get("workflow_run", {}).get("id", 0))
    head, job_id = _source_codeql_job(api, run_id, workflow_id)
    log = api.raw(f"actions/jobs/{job_id}/logs", MAX_LOG_BYTES)
    digests = logged_digests(log.decode("utf-8", "replace"), run_id, head)
    archive = api.raw(f"actions/artifacts/{int(artifact['id'])}/zip", MAX_ZIP_BYTES)
    try:
        members = zipfile.ZipFile(io.BytesIO(archive))
    except zipfile.BadZipFile as error:
        raise ReuseError("artifact is not a zip") from error
    return _proven(members, digests, wanted)


def fetch(
    api: Api,
    workflow: str,
    base: str,
    languages: Iterable[str],
    run_id: int,
    sources: dict[str, int] | None = None,
) -> dict[str, bytes]:
    """language -> verified base SARIF; empty on any doubt.

    ``sources`` receives language -> the run id the result was analysed in.
    """
    wanted = {language: key(workflow, base, language) for language in languages}
    if not wanted:
        return {}
    workflow_id = int(api.json(f"actions/runs/{run_id}")["workflow_id"])
    name = urllib.parse.quote(artifact_name(base), safe="")
    listing = api.json(f"actions/artifacts?name={name}&per_page=100").get(
        "artifacts", []
    )
    candidates = sorted(
        (a for a in listing if int(a.get("workflow_run", {}).get("id", 0)) != run_id),
        key=lambda a: str(a.get("created_at", "")),
        reverse=True,
    )[:MAX_CANDIDATES]
    proven: dict[str, bytes] = {}
    for artifact in candidates:
        remaining = {lang: k for lang, k in wanted.items() if lang not in proven}
        if not remaining:
            break
        try:
            found = verify_candidate(api, artifact, workflow_id, remaining)
            proven.update(found)
            if sources is not None:
                source = int(artifact["workflow_run"]["id"])
                sources.update(dict.fromkeys(found, source))
        except (ReuseError, TypeError, *MEMBER_ERRORS) as error:
            print(
                f"CodeQL base reuse: candidate {artifact.get('id')} rejected: {error}"
            )
    return proven


def stage(
    workflow: str,
    base: str,
    languages: Iterable[str],
    skip: Iterable[str],
    results: Path,
    destination: Path,
    run_id: int,
    head: str,
) -> list[str]:
    """Copy analysed base SARIF under its key; return the lines to log after upload."""
    if not SHA.match(head):
        raise ReuseError("the head is not a full commit sha")
    skipped = set(skip)
    destination.mkdir(parents=True, exist_ok=True)
    lines = []
    for value in languages:
        language = language_of(value)
        if language in skipped:
            continue
        data = (results / f"base-{language}.sarif").read_bytes()
        if not is_sarif(data):
            continue
        wanted = key(workflow, base, language)
        (destination / f"{wanted}.sarif").write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        lines.append(f"{MARKER} key={wanted} sha256={digest} run={run_id} head={head}")
    return lines


# --------------------------------------------------------------------------- cli


def run_head(env: Mapping[str, str]) -> str:
    """The sha the runs API reports as this run's ``head_sha``."""
    event_path = env.get("GITHUB_EVENT_PATH", "")
    if (
        env.get("GITHUB_EVENT_NAME") in ("pull_request", "pull_request_target")
        and event_path
    ):
        try:
            event = json.loads(Path(event_path).read_text(encoding="utf-8"))
            return str(event["pull_request"]["head"]["sha"])
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ReuseError("the pull request event has no head sha") from error
    return env.get("GITHUB_SHA", "")


def _temp(env: Mapping[str, str]) -> Path:
    root = env.get("RUNNER_TEMP", "")
    if not root:
        raise ReuseError("RUNNER_TEMP is not set")
    return Path(root)


def _workflow_text(temp: Path) -> str:
    """org-ci.yml as fetched, byte for byte (no newline translation)."""
    return (temp / CORE_DIR / WORKFLOW_PATH).read_bytes().decode("utf-8")


def _languages(env: Mapping[str, str], name: str) -> list[str]:
    return [language_of(value) for value in env.get(name, "").split()]


def _write_output(env: Mapping[str, str], line: str) -> None:
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        stream.write(line + "\n")


def _reuse(env: Mapping[str, str], temp: Path) -> dict[str, tuple[bytes, int]]:
    if env.get(KILL_SWITCH_ENV, "") != "on":
        raise ReuseError(f"{KILL_SWITCH_ENV} is not on: reuse is switched off")
    workflow = _workflow_text(temp)
    version, _ = bundle(workflow)
    if env.get("L9_CODEQL_VERSION", "").strip() != version:
        raise ReuseError("installed CodeQL is not the pinned bundle version")
    api = Api(env["GITHUB_API_URL"], env["GITHUB_REPOSITORY"], env["GITHUB_TOKEN"])
    sources: dict[str, int] = {}
    proven = fetch(
        api,
        workflow,
        env.get("L9_CODEQL_BASE", ""),
        _languages(env, "L9_CODEQL_LANGUAGES"),
        int(env["GITHUB_RUN_ID"]),
        sources,
    )
    return {language: (data, sources[language]) for language, data in proven.items()}


def cmd_fetch(env: Mapping[str, str]) -> int:
    """Write verified base SARIF and the hand-off record; never fails."""
    reused: dict[str, tuple[bytes, int]] = {}
    try:
        temp = _temp(env)
        # A record left by anything earlier never describes this run.
        (temp / RECORD_FILE).unlink(missing_ok=True)
        reused = _reuse(env, temp)
        results = temp / RESULTS_DIR
        results.mkdir(parents=True, exist_ok=True)
        for language, (data, _) in sorted(reused.items()):
            (results / f"base-{language}.sarif").write_bytes(data)
        if reused:
            pairs = "".join(
                f"{lang}:{run}\n" for lang, (_, run) in sorted(reused.items())
            )
            (temp / RECORD_FILE).write_text(pairs, encoding="utf-8")
    except (ReuseError, KeyError, ValueError, OSError) as error:
        print(f"CodeQL base reuse: none ({error}); the base is analysed")
        reused = {}
    names = sorted(reused)
    _write_output(env, f"reused={' '.join(names)}")
    _write_output(env, f"source={' '.join(f'{n}:{reused[n][1]}' for n in names)}")
    print(f"CodeQL base reuse: {' '.join(names) or 'none'}")
    return 0


def cmd_stage(env: Mapping[str, str]) -> int:
    """Stage the analysed base under its key and write the lines to log."""
    temp = _temp(env)
    workflow = _workflow_text(temp)
    lines = stage(
        workflow,
        env.get("L9_CODEQL_BASE", ""),
        _languages(env, "L9_CODEQL_LANGUAGES"),
        _languages(env, "L9_CODEQL_SKIP"),
        temp / RESULTS_DIR,
        temp / STAGE_DIR,
        int(env["GITHUB_RUN_ID"]),
        run_head(env),
    )
    (temp / LINES_FILE).write_text(
        "".join(f"{line}\n" for line in lines), encoding="utf-8"
    )
    _write_output(env, f"count={len(lines)}")
    print(f"CodeQL base staged: {len(lines)} language(s)")
    return 0


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    command = (sys.argv[1:] if argv is None else argv)[:1]
    if command == ["fetch"]:
        return cmd_fetch(env)
    if command == ["stage"]:
        return cmd_stage(env)
    print("usage: codeql_base_reuse.py fetch|stage (inputs from the environment)")
    return 2


if __name__ == "__main__":
    sys.exit(main())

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

1. the artifact's run has the same ``workflow_id`` as this run (GitHub assigns
   it to Core's required workflow; a workflow a pull request adds gets another);
2. that run has exactly one job named ``CodeQL`` and it concluded ``success``;
3. that job's own log carries, at the start of a line, exactly one
   ``L9-CODEQL-BASE v1`` line for the key, naming that run's id and head sha
   (a commit cannot contain its own hash and a run id does not exist before the
   run, so repository content the job reads cannot forge the line);
4. the artifact's member for the key hashes to the logged sha256 and is a SARIF
   document.

The key binds the base sha, the CodeQL bundle version and checksum, the
language, the query suite, and the digest of the analyse step's script, all
read from org-ci.yml at the workflow's own revision.

    codeql_base_reuse.py key     --workflow F --base SHA --language L
    codeql_base_reuse.py fetch   --workflow F --base SHA --languages "L ..." \\
                                 --codeql EXE --out DIR    (prints reused=...)
    codeql_base_reuse.py stage   --workflow F --base SHA --languages "L ..." \\
                                 --skip "L ..." --results DIR --stage DIR \\
                                 --run-id ID --head SHA --lines FILE

``fetch`` never fails: any error reuses nothing and the base is analysed.
"""

from __future__ import annotations

import argparse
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
from collections.abc import Callable, Iterable, Mapping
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
TIMEOUT_S = 30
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


def _step_block(workflow: str, identifier: str) -> str:
    """The text of the org-ci.yml codeql job step with this id."""
    job = re.search(r"(?ms)^  codeql:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", workflow)
    if job is None:
        raise ReuseError("org-ci.yml has no codeql job")
    steps = re.split(r"(?m)^(?= {6}- )", job.group(1))
    found = [
        s for s in steps if re.search(rf"(?m)^ {{8}}id: {re.escape(identifier)}$", s)
    ]
    if len(found) != 1:
        raise ReuseError(f"the codeql job has no single {identifier!r} step")
    return found[0]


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


def workflow_blob(workflow: str) -> str:
    """The git blob sha of org-ci.yml at the workflow's own revision."""
    data = workflow.encode("utf-8")
    return hashlib.sha1(
        b"blob %d\0" % len(data) + data, usedforsecurity=False
    ).hexdigest()


def key(workflow: str, base: str, language: str) -> str:
    if not SHA.match(base):
        raise ReuseError("the base is not a full commit sha")
    if not re.fullmatch(r"[a-z]+", language):
        raise ReuseError(f"not a CodeQL language: {language!r}")
    version, checksum = bundle(workflow)
    document = {
        "schema": SCHEMA,
        "base": base,
        "bundle_version": version,
        "bundle_sha256": checksum,
        "language": language,
        "suite": SUITE.format(language=language),
        "workflow_blob": workflow_blob(workflow),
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
        except (urllib.error.URLError, OSError, TimeoutError) as error:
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


def verify_candidate(
    api: Api, artifact: Mapping[str, Any], workflow_id: int, wanted: Mapping[str, str]
) -> dict[str, bytes]:
    """language -> SARIF bytes for every wanted key this artifact proves."""
    if artifact.get("expired"):
        raise ReuseError("artifact expired")
    run_id = int(artifact.get("workflow_run", {}).get("id", 0))
    run = api.json(f"actions/runs/{run_id}")
    if int(run.get("workflow_id", -1)) != workflow_id:
        raise ReuseError(f"run {run_id} is not this required workflow")
    if run.get("event") not in SOURCE_EVENTS:
        raise ReuseError(
            f"run {run_id} event {run.get('event')!r} is not a source event"
        )
    head_repository = (run.get("head_repository") or {}).get("full_name")
    if not head_repository or str(head_repository).lower() != api.repository.lower():
        raise ReuseError(
            f"run {run_id} head repository {head_repository!r} is not this one"
        )
    head = str(run.get("head_sha", ""))
    if not SHA.match(head):
        raise ReuseError(f"run {run_id} has no head sha")
    jobs = api.json(f"actions/runs/{run_id}/jobs?filter=latest&per_page=100").get(
        "jobs", []
    )
    named = [j for j in jobs if j.get("name") == JOB_NAME]
    if len(named) != 1 or named[0].get("conclusion") != "success":
        raise ReuseError(f"run {run_id} has no single successful {JOB_NAME} job")
    if int(named[0].get("run_id", run_id)) != run_id:
        raise ReuseError(f"the {JOB_NAME} job is not of run {run_id}")
    base_steps = [
        s for s in named[0].get("steps") or [] if s.get("name") == BASE_STEP_NAME
    ]
    if len(base_steps) != 1 or base_steps[0].get("conclusion") != "success":
        raise ReuseError(f"run {run_id}: the base-analysis step did not succeed")
    log = api.raw(f"actions/jobs/{int(named[0]['id'])}/logs", MAX_LOG_BYTES)
    digests = logged_digests(log.decode("utf-8", "replace"), run_id, head)
    archive = api.raw(f"actions/artifacts/{int(artifact['id'])}/zip", MAX_ZIP_BYTES)
    try:
        members = zipfile.ZipFile(io.BytesIO(archive))
    except zipfile.BadZipFile as error:
        raise ReuseError("artifact is not a zip") from error
    proven: dict[str, bytes] = {}
    for language, wanted_key in wanted.items():
        logged = digests.get(wanted_key, set())
        if len(logged) != 1:
            continue  # unlogged, or two digests for one key: doubt
        try:
            data = members.read(f"{wanted_key}.sarif")
        except KeyError:
            continue
        if hashlib.sha256(data).hexdigest() != next(iter(logged)) or not is_sarif(data):
            continue
        proven[language] = data
    return proven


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
        except (ReuseError, KeyError, TypeError, ValueError) as error:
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
    for language in languages:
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


def _installed_version(codeql: str) -> str:
    completed = subprocess.run(
        [codeql, "version", "--format=terse"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return completed.stdout.strip()


def _cmd_fetch(
    args: argparse.Namespace, env: Mapping[str, str], out: Callable[[str], None]
) -> int:
    reused: list[str] = []
    sources: dict[str, int] = {}
    try:
        if env.get(KILL_SWITCH_ENV, "") != "on":
            raise ReuseError(f"{KILL_SWITCH_ENV} is not on: reuse is switched off")
        workflow = Path(args.workflow).read_text(encoding="utf-8")
        version, _ = bundle(workflow)
        if _installed_version(args.codeql) != version:
            raise ReuseError("installed CodeQL is not the pinned bundle version")
        api = Api(env["GITHUB_API_URL"], env["GITHUB_REPOSITORY"], env["GITHUB_TOKEN"])
        proven = fetch(
            api,
            workflow,
            args.base,
            args.languages.split(),
            int(env["GITHUB_RUN_ID"]),
            sources,
        )
        results = Path(args.out)
        results.mkdir(parents=True, exist_ok=True)
        for language, data in sorted(proven.items()):
            (results / f"base-{language}.sarif").write_bytes(data)
            reused.append(language)
    except (
        ReuseError,
        KeyError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
    ) as error:
        print(f"CodeQL base reuse: none ({error}); the base is analysed")
        reused = []
        sources = {}
    if args.record:
        record = Path(args.record)
        if reused:
            record.write_text(
                "".join(f"{lang}:{sources[lang]}\n" for lang in reused),
                encoding="utf-8",
            )
        else:
            record.unlink(missing_ok=True)
    out(f"reused={' '.join(reused)}")
    out(f"source={' '.join(f'{lang}:{sources[lang]}' for lang in reused)}")
    print(f"CodeQL base reuse: {' '.join(reused) or 'none'}")
    return 0


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("key", "fetch", "stage"):
        command = sub.add_parser(name)
        command.add_argument("--workflow", required=True)
        command.add_argument("--base", required=True)
    sub.choices["key"].add_argument("--language", required=True)
    sub.choices["fetch"].add_argument("--languages", required=True)
    sub.choices["fetch"].add_argument("--codeql", required=True)
    sub.choices["fetch"].add_argument("--out", required=True)
    # The analyse step's hand-off: one "<language>:<run id>" line per reuse.
    sub.choices["fetch"].add_argument("--record", default="")
    for option in (
        "--languages",
        "--skip",
        "--results",
        "--stage",
        "--run-id",
        "--lines",
    ):
        sub.choices["stage"].add_argument(
            option, required=option != "--skip", default=""
        )
    # The run's head as the runs API reports it (``head_sha``): the pull
    # request's head on pull_request, else GITHUB_SHA. Default: the runner's.
    sub.choices["stage"].add_argument("--head", default="")
    args = parser.parse_args(argv)

    def write_output(line: str) -> None:
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
            stream.write(line + "\n")

    if args.command == "key":
        print(
            key(
                Path(args.workflow).read_text(encoding="utf-8"),
                args.base,
                args.language,
            )
        )
        return 0
    if args.command == "fetch":
        return _cmd_fetch(args, env, write_output)
    workflow = Path(args.workflow).read_text(encoding="utf-8")
    head = args.head or run_head(env)
    lines = stage(
        workflow,
        args.base,
        args.languages.split(),
        args.skip.split(),
        Path(args.results),
        Path(args.stage),
        int(args.run_id),
        head,
    )
    Path(args.lines).write_text(
        "".join(f"{line}\n" for line in lines), encoding="utf-8"
    )
    print(f"CodeQL base staged: {len(lines)} language(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

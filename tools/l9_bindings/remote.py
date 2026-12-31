"""What the producer actually published.

Three questions, answered without trusting anything local:

* **Is a tag present?** ``git ls-remote --exit-code`` is tri-state: exit 0
  present, 2 absent, anything else (notably 128) unreachable. Collapsing
  "unreachable" into "absent" is how a consumer silently decides a release does
  not exist because the network blinked, so the third state is a hard error.
* **What is the channel head?** The newest ``vMAJOR.MINOR.PATCH`` in the
  channel, with its peeled commit. ``ls-remote`` only emits the ``^{}`` peel
  line when the pattern is wider than one exact ref, so the channel query uses
  ``refs/tags/vN.*``; the presence query uses the exact ref and reads only
  presence from it.
* **What is the release identity?** ``l9-release.json`` when the producer
  publishes one, otherwise derived from the tag and ``SHA256SUMS``. The
  derived form is weaker (no channel assertion) and is reported as such, so a
  consumer can tell an adopted producer from a legacy one.

The token never reaches ``argv``: git receives it through a credential helper
that reads the environment, and the REST calls carry it in a header.
"""

from __future__ import annotations

import enum
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.client import HTTPException

API = "https://api.github.com"
_VERSION = re.compile(r"^v(?P<version>[0-9]+\.[0-9]+\.[0-9]+)$")
# A digest the release identity document attests in a top-level field.
_ATTESTED = re.compile(r"sha256:(?P<hex>[0-9a-f]{64})")
# The *name* of the environment variable that carries the token, never a
# token. Named for what it is: an assignment to a variable called ``_TOKEN``
# reads to a credential scanner as a hardcoded secret, and Core's required
# ``L9-PYTHON-HARDCODED-CREDENTIAL`` rule accepts no inline suppression.
_TOKEN_VARIABLE = "L9_GIT_TOKEN"


class RemoteError(Exception):
    """The producer's state could not be established, so nothing may proceed."""


class RemoteState(enum.Enum):
    PRESENT = "present"
    ABSENT = "absent"
    UNREACHABLE = "unreachable"


@dataclass(frozen=True)
class ChannelHead:
    channel: str
    tag: str
    version: str
    commit: str
    object_sha: str | None

    @property
    def key(self) -> tuple[int, int, int]:
        major, minor, patch = self.version.split(".")
        return int(major), int(minor), int(patch)


@dataclass(frozen=True)
class ReleaseIdentity:
    repository: str
    channel: str
    tag: str
    version: str
    commit: str
    files: dict[str, str]
    source: str
    release_url: str | None
    #: Digests the release identity document attests beyond its files: each
    #: top-level ``l9-release.json`` field whose value is ``sha256:<64 hex>``
    #: (for example the semantic compiler's ``package_digest``, a digest over
    #: its source tree at the release commit), keyed by field name, bare hex.
    attestations: dict[str, str] = field(default_factory=dict)
    #: Every asset of the GitHub release, by name, with the bare sha256 hex
    #: GitHub computed for it, or ``None`` when GitHub reports no digest.
    #: Empty for a tag with no release object.
    assets: dict[str, str | None] = field(default_factory=dict)


def _git(
    arguments: list[str], token: str | None, cwd: str | None = None
) -> subprocess.CompletedProcess[str]:
    command = ["git"]
    if token:
        helper = (
            '!f() { echo username=x-access-token; echo "password=$'
            + _TOKEN_VARIABLE
            + '"; }; f'
        )
        command += ["-c", "credential.helper=", "-c", f"credential.helper={helper}"]
    command += arguments
    environment = {"GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        command,
        cwd=cwd,
        env={**os.environ, **environment, _TOKEN_VARIABLE: token or ""},
        capture_output=True,
        text=True,
        check=False,
    )


def _refs(repository: str, pattern: str, token: str | None) -> dict[str, str]:
    url = f"https://github.com/{repository}.git"
    result = _git(["ls-remote", "--tags", url, pattern], token)
    if result.returncode != 0:
        raise RemoteError(
            f"git ls-remote {repository} {pattern} failed with "
            f"{result.returncode}: {result.stderr.strip() or 'no output'}"
        )
    refs: dict[str, str] = {}
    for line in result.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if len(sha) != 40 or not ref.startswith("refs/tags/"):
            continue
        refs[ref.removeprefix("refs/tags/")] = sha
    return refs


def tag_state(repository: str, tag: str, token: str | None = None) -> RemoteState:
    url = f"https://github.com/{repository}.git"
    result = _git(
        ["ls-remote", "--exit-code", "--tags", url, f"refs/tags/{tag}"], token
    )
    if result.returncode == 0:
        return RemoteState.PRESENT
    if result.returncode == 2:
        return RemoteState.ABSENT
    raise RemoteError(
        f"git ls-remote {repository} refs/tags/{tag} failed with "
        f"{result.returncode}: {result.stderr.strip() or 'no output'}"
    )


def channel_head(
    repository: str, channel: str, token: str | None = None
) -> ChannelHead | None:
    """Newest release in the channel, or ``None`` when it holds none."""
    refs = _refs(repository, f"refs/tags/{channel}.*", token)
    best: tuple[tuple[int, int, int], str, str] | None = None
    for name, sha in refs.items():
        if name.endswith("^{}"):
            continue
        match = _VERSION.match(name)
        if match is None:
            continue
        peeled = refs.get(f"{name}^{{}}")
        commit = peeled or sha
        major, minor, patch = (int(part) for part in match.group("version").split("."))
        key = (major, minor, patch)
        if best is None or key > best[0]:
            best = (key, name, commit)
    if best is None:
        return None
    _, name, commit = best
    match = _VERSION.match(name)
    assert match is not None
    direct = refs[name]
    return ChannelHead(
        channel=channel,
        tag=name,
        version=match.group("version"),
        commit=commit,
        object_sha=direct if direct != commit else None,
    )


def release_at(
    repository: str, channel: str, version: str, token: str | None = None
) -> ChannelHead | None:
    """The release ``v<version>`` in the channel, or ``None`` when it is absent.

    The counterpart of ``channel_head`` for a binding whose target version is
    named from outside (a deployed readiness version). It reads the same
    channel listing, so the tag's peeled commit is resolved the same way, and
    it never substitutes another release: a version the channel does not hold
    is ``None``, and the caller blocks on it.
    """
    tag = f"v{version}"
    if _VERSION.match(tag) is None or not tag.startswith(f"{channel}."):
        return None
    refs = _refs(repository, f"refs/tags/{channel}.*", token)
    direct = refs.get(tag)
    if direct is None:
        return None
    commit = refs.get(f"{tag}^{{}}") or direct
    return ChannelHead(
        channel=channel,
        tag=tag,
        version=version,
        commit=commit,
        object_sha=direct if direct != commit else None,
    )


#: What a connection lost after the request was sent raises: ``urllib`` wraps only
#: a failure to send it in ``URLError``. A timeout is an ``OSError``; a body that
#: ends early is an ``HTTPException``.
LOST = (OSError, HTTPException)


def error_text(error: urllib.error.HTTPError) -> str:
    """What an HTTP error says, unless the connection is lost while it is read."""
    try:
        return error.read().decode("utf-8", "replace")
    except LOST as lost:
        return f"(its text was lost: {lost!r})"


#: How long a read waits before each repeat after a lost connection or a 5xx, in
#: seconds. Their number bounds every read: one try, and one more per pause.
PAUSES = (2.0, 4.0)
#: GitHub: a limit that names no time is over after a minute at the earliest.
LIMIT_PAUSE = 60.0
#: The longest single wait. A limit that lasts longer fails the read at once:
#: asking before GitHub allows it extends the limit.
LONGEST_PAUSE = 60.0
#: Module-level so tests drive them.
_sleep = time.sleep
_now = time.time


def _seconds(value: str | None) -> float | None:
    return float(value) if value is not None and value.isdecimal() else None


def _limit_pause(error: urllib.error.HTTPError, text: str) -> float | None:
    """How long GitHub asks to wait when ``error`` is its rate limit, else ``None``.

    A 403 is also how GitHub refuses for good, so it is a limit only when a
    header or its text says so.
    """
    headers = error.headers
    after = _seconds(headers.get("Retry-After"))
    if after is not None:
        return after
    if headers.get("X-RateLimit-Remaining") == "0":
        reset = _seconds(headers.get("X-RateLimit-Reset"))
        return LIMIT_PAUSE if reset is None else max(reset - _now(), 0.0) + 1.0
    if error.code == 429 or "rate limit" in text.lower():
        return LIMIT_PAUSE
    return None


def _repeat_after(error: Exception, pause: float) -> tuple[float | None, Exception]:
    """The wait before asking again, or ``None``, and the error to report.

    ``pause`` is the wait for a failure that names none.
    """
    if not isinstance(error, urllib.error.HTTPError) or error.code >= 500:
        return pause, error
    if error.code not in (403, 429):
        return None, error
    try:
        body = error.read()
    except LOST:
        body = b""
    else:
        # An error's text can be read once, and the caller still reports it.
        error = urllib.error.HTTPError(
            error.url, error.code, error.msg, error.headers, io.BytesIO(body)
        )
    wait = _limit_pause(error, body.decode("utf-8", "replace"))
    return (None if wait is None or wait > LONGEST_PAUSE else wait), error


def send(request: urllib.request.Request) -> tuple[int, bytes]:
    """The answer to ``request``. A GET is asked again after a failure that passes.

    What passes is a connection that is lost or times out, a 5xx, and a rate
    limit that ends soon. Any other answer is final. When no try succeeds, the last
    error is raised as ``urllib`` raised it, so a caller still fails closed in its own
    words. Any other method is sent exactly once: an answer that is lost does
    not prove that the write did not happen.
    """
    pauses = list(PAUSES) if request.get_method() == "GET" else []
    while True:
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, response.read()
        except LOST as error:  # HTTPError and URLError are OSErrors
            if not pauses:
                raise
            wait, failure = _repeat_after(error, pauses.pop(0))
            if wait is None:
                raise failure from None
        print(
            f"bindings: GET {request.full_url} failed ({failure!r}); "
            f"asking again in {wait:g}s",
            file=sys.stderr,
        )
        _sleep(wait)


def _request(
    url: str, token: str | None, accept: str = "application/vnd.github+json"
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, method="GET")
    request.add_header("Accept", accept)
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        return send(request)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return 404, b""
        raise RemoteError(f"GET {url} failed with HTTP {error.code}") from error
    except urllib.error.URLError as error:
        raise RemoteError(f"GET {url} failed: {error.reason}") from error
    except LOST as error:
        raise RemoteError(f"GET {url} failed: {error!r}") from error


def _release(repository: str, tag: str, token: str | None) -> dict | None:
    status, body = _request(f"{API}/repos/{repository}/releases/tags/{tag}", token)
    if status == 404:
        return None
    try:
        document = json.loads(body)
    except json.JSONDecodeError as error:
        raise RemoteError(f"release {tag} of {repository} is not JSON") from error
    if not isinstance(document, dict):
        raise RemoteError(f"release {tag} of {repository} is not an object")
    return document


def _asset(release: dict, name: str, token: str | None) -> bytes | None:
    for asset in release.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") == name:
            url = asset.get("url")
            if not isinstance(url, str):
                raise RemoteError(f"asset {name} carries no API url")
            status, body = _request(url, token, accept="application/octet-stream")
            if status != 200:
                raise RemoteError(f"asset {name} could not be downloaded")
            return body
    return None


def _assets(release: dict) -> dict[str, str | None]:
    assets: dict[str, str | None] = {}
    for asset in release.get("assets") or []:
        if not isinstance(asset, dict) or not isinstance(asset.get("name"), str):
            continue
        digest = asset.get("digest")
        match = _ATTESTED.fullmatch(digest) if isinstance(digest, str) else None
        assets[asset["name"]] = match.group("hex") if match else None
    return assets


def _sums(body: bytes, tag: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in body.decode("utf-8").splitlines():
        digest, separator, name = line.partition("  ")
        if separator and len(digest) == 64 and name:
            entries[name] = digest
    if not entries:
        raise RemoteError(f"SHA256SUMS of {tag} names no artifact")
    return entries


def release_asset(
    repository: str, tag: str, name: str, token: str | None = None
) -> bytes | None:
    """One named asset of a release, or ``None`` when either is absent.

    A producer that publishes no release object and one that publishes a
    release without this asset are the same answer to the caller ("there is
    nothing to read"), and neither is an error: the caller decides whether
    the absence blocks it.
    """

    release = _release(repository, tag, token)
    if release is None:
        return None
    return _asset(release, name, token)


def fetch_identity(
    repository: str,
    head: ChannelHead,
    token: str | None = None,
) -> ReleaseIdentity:
    """The identity a consumer may pin: document when present, else derived."""
    release = _release(repository, head.tag, token)
    if release is None:
        return ReleaseIdentity(
            repository=repository,
            channel=head.channel,
            tag=head.tag,
            version=head.version,
            commit=head.commit,
            files={},
            source="tag-only",
            release_url=None,
        )
    url = release.get("html_url") if isinstance(release.get("html_url"), str) else None
    document_bytes = _asset(release, "l9-release.json", token)
    if document_bytes is not None:
        try:
            document = json.loads(document_bytes)
        except json.JSONDecodeError as error:
            raise RemoteError(f"l9-release.json of {head.tag} is not JSON") from error
        if not isinstance(document, dict):
            raise RemoteError(f"l9-release.json of {head.tag} is not an object")
        expected = {
            "schema": "l9.release-identity/v1",
            "repository": repository,
            "tag": head.tag,
            "version": head.version,
            "commit": head.commit,
            "channel": head.channel,
        }
        for name, value in expected.items():
            if document.get(name) != value:
                raise RemoteError(
                    f"l9-release.json of {head.tag} says {name}="
                    f"{document.get(name)!r}, but the tag says {value!r}"
                )
        files = document.get("files")
        if not isinstance(files, dict) or not files:
            raise RemoteError(f"l9-release.json of {head.tag} names no artifact")
        attestations = {
            str(name): match.group("hex")
            for name, value in document.items()
            if name not in expected
            and isinstance(value, str)
            and (match := _ATTESTED.fullmatch(value)) is not None
        }
        return ReleaseIdentity(
            repository=repository,
            channel=head.channel,
            tag=head.tag,
            version=head.version,
            commit=head.commit,
            files={str(name): str(digest) for name, digest in files.items()},
            source="document",
            release_url=url,
            attestations=attestations,
            assets=_assets(release),
        )
    sums_bytes = _asset(release, "SHA256SUMS", token)
    return ReleaseIdentity(
        repository=repository,
        channel=head.channel,
        tag=head.tag,
        version=head.version,
        commit=head.commit,
        files=_sums(sums_bytes, head.tag) if sums_bytes else {},
        source="derived",
        release_url=url,
        assets=_assets(release),
    )


def workflow_run(
    repository: str, workflow: str, commit: str, tag: str, token: str | None
) -> int:
    """The one successful run of ``workflow`` at ``commit``: the release's run.

    Read from the producer's own Actions history, never from prose. Runs on the
    release tag are preferred over runs of the same commit on a branch; zero
    runs, or more than one after that preference, is a refusal naming the
    count, because picking one would be a guess.
    """
    name = workflow.rsplit("/", 1)[-1]
    url = (
        f"{API}/repos/{repository}/actions/workflows/{name}/runs"
        f"?head_sha={commit}&status=success&per_page=100"
    )
    status, body = _request(url, token)
    if status == 404:
        raise RemoteError(f"{repository} has no workflow {workflow}")
    try:
        document = json.loads(body)
    except json.JSONDecodeError as error:
        raise RemoteError(f"the runs of {workflow} are not JSON") from error
    runs = [
        run
        for run in (document.get("workflow_runs") or [])
        if isinstance(run, dict)
        and run.get("path") == workflow
        and run.get("head_sha") == commit
        and run.get("conclusion") == "success"
        and isinstance(run.get("id"), int)
    ]
    on_tag = [run for run in runs if run.get("head_branch") == tag]
    chosen = on_tag or runs
    if len(chosen) != 1:
        raise RemoteError(
            f"{repository} {workflow} has {len(chosen)} successful run(s) at "
            f"{commit[:8]} ({tag}); exactly one is the release's run"
        )
    return int(chosen[0]["id"])

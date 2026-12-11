"""The version a producer reports as deployed.

A binding with ``version_source: {kind: deployed-readiness, url, field}``
targets what is running, not what was last released: the operator releases
*and deploys* to unlock a capability, and the deployed version is the one a
consumer must use. The readiness endpoint is that fact's owner, so it is read
directly:

* HTTPS only, before and after any redirect — a downgrade is refused, not
  followed;
* bounded: a timeout and a body cap, so a slow or hostile endpoint cannot stall
  or exhaust the engine;
* unauthenticated: no token is sent, because the endpoint is public and a
  GitHub token must never reach a host that is not GitHub.

Every failure is a ``ReadinessError``. The caller turns it into a ``blocked``
verdict; it never falls back to the channel head, because "the deployed
version could not be read" is not evidence that the newest release is the
deployed one.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from .model import VersionSource

TIMEOUT_SECONDS = 10
MAX_BYTES = 1 << 20
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


class ReadinessError(Exception):
    """The deployed version could not be established, so nothing may move."""


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise ReadinessError(f"{req.full_url} redirected off HTTPS to {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_HttpsOnlyRedirect())


def fetch(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ReadinessError(f"{url} is not an https:// URL")
    request = urllib.request.Request(url, method="GET")
    request.add_header("Accept", "application/json")
    try:
        with _opener().open(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as error:
        raise ReadinessError(f"GET {url} failed with HTTP {error.code}") from error
    except urllib.error.URLError as error:
        raise ReadinessError(f"GET {url} failed: {error.reason}") from error
    except (TimeoutError, OSError) as error:
        raise ReadinessError(f"GET {url} failed: {error}") from error
    if len(body) > MAX_BYTES:
        raise ReadinessError(f"GET {url} returned more than {MAX_BYTES} bytes")
    return body


def version_from(body: bytes, source: VersionSource) -> str:
    """The version string at ``source.field`` in a readiness document."""
    try:
        document = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ReadinessError(f"{source.url} did not return JSON") from error
    value: object = document
    for part in source.field.split("."):
        if not isinstance(value, dict) or part not in value:
            raise ReadinessError(f"{source.url} reports no {source.field}")
        value = value[part]
    if not isinstance(value, str) or not VERSION.match(value):
        raise ReadinessError(
            f"{source.url} {source.field} is {value!r}, not a MAJOR.MINOR.PATCH version"
        )
    return value


def deployed_version(source: VersionSource) -> str:
    return version_from(fetch(source.url), source)

"""The version a producer reports as deployed.

A binding with ``version_source: {kind: deployed-readiness, url, field}``
targets what is running, not what was last released: the operator releases
*and deploys* to unlock a capability, and the deployed version is the one a
consumer must use. The readiness endpoint is that fact's owner, so it is read
directly:

* HTTPS only, before and after any redirect — a downgrade is refused, not
  followed;
* public addresses only: a host that resolves to a private, loopback,
  link-local, unspecified, multicast, reserved, carrier-grade NAT or NAT64
  address is refused, for the first URL and every redirect target (whose
  ``Location`` value is never echoed), and the address actually connected to
  is checked again, so a name that re-resolves between the check and the
  connect cannot reach an internal service;
* bounded: one deadline covers resolution, connect, every redirect and the
  body, plus a body cap, so a slow or hostile endpoint cannot stall or exhaust
  the engine;
* exactly HTTP 200 at the end: any other final status is a failure;
* unauthenticated: no token is sent, because the endpoint is public and a
  GitHub token must never reach a host that is not GitHub.

Every failure is a ``ReadinessError`` whose text names the URL, the field and
the reason, never the response body or the field's value: what the endpoint
returns is untrusted and must not reach a verdict, a log or a pull request.
The caller turns it into a ``blocked`` verdict; it never falls back to the
channel head, because "the deployed version could not be read" is not evidence
that the newest release is the deployed one.

A deployed version *older* than the consumer's pin is followed, not refused:
a rollback on the deployment is the operator's decision, and the consumer
follows it down (operator ruling 2026-12-11, "that which is on c1 is that
which should be used").
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .model import VersionSource

TIMEOUT_SECONDS = 10
MAX_BYTES = 1 << 20
VERSION = re.compile(r"^\d+\.\d+\.\d+$", re.ASCII)


class ReadinessError(Exception):
    """The deployed version could not be established, so nothing may move."""


_TRANSLATED_NETWORKS = (
    # Carrier-grade NAT shared space (RFC 6598): not global, yet Python does
    # not flag it private.
    ("carrier-grade NAT", ipaddress.ip_network("100.64.0.0/10")),
    # NAT64 prefixes (RFC 6052, RFC 8215): an IPv6 address here is a
    # translated IPv4 address, possibly an internal one.
    ("NAT64", ipaddress.ip_network("64:ff9b::/96")),
    ("NAT64", ipaddress.ip_network("64:ff9b:1::/48")),
)


def _forbidden(address: str) -> str | None:
    """Why an address may not be contacted, or ``None`` when it is public."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return "is not an IP address"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    for reason, network in _TRANSLATED_NETWORKS:
        if ip.version == network.version and ip in network:
            return f"is a {reason} address"
    for reason, flagged in (
        ("loopback", ip.is_loopback),
        ("link-local", ip.is_link_local),
        ("unspecified", ip.is_unspecified),
        ("private", ip.is_private),
        ("multicast", ip.is_multicast),
        ("reserved", ip.is_reserved),
    ):
        if flagged:
            article = "an" if reason[0] in "aeiou" else "a"
            return f"is {article} {reason} address"
    return None


def check_host(url: str, shown: str | None = None) -> None:
    """Refuse a URL whose host is, or resolves to, a non-public address.

    ``shown`` replaces the URL, its host and the resolved address in error
    text. A redirect target comes from the endpoint's ``Location`` header, so
    the redirect check passes it and the error never repeats the endpoint's
    output.
    """
    host = urllib.parse.urlsplit(url).hostname
    if not host:
        raise ReadinessError(f"{shown or url} names no host")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as error:
        if shown is not None:
            raise ReadinessError(f"{shown} does not resolve") from error
        raise ReadinessError(f"{url}: {host} does not resolve ({error})") from error
    if not infos:
        raise ReadinessError(f"{shown or url} does not resolve")
    for info in infos:
        address = str(info[4][0])
        reason = _forbidden(address)
        if reason is None:
            continue
        if shown is not None:
            raise ReadinessError(f"{shown} resolves to an address that {reason}")
        raise ReadinessError(f"{url}: {host} resolves to {address}, which {reason}")


class _PublicHTTPSConnection(http.client.HTTPSConnection):
    """Checks the address actually connected to, closing the rebinding gap."""

    def connect(self) -> None:
        super().connect()
        peer = self.sock.getpeername()[0] if self.sock is not None else ""
        reason = _forbidden(str(peer))
        if reason is None:
            return
        self.close()
        tunnel = getattr(self, "_tunnel_host", None)
        if tunnel:
            # Through an HTTPS proxy the socket's peer is the proxy, not the
            # readiness host, so the host's own address cannot be verified.
            # Refused (fail closed), and said so: naming the proxy as if it
            # were the readiness host sends whoever reads it the wrong way.
            raise ReadinessError(
                f"{tunnel} was reached through an HTTPS proxy at {peer}, which "
                f"{reason}; a readiness read through a proxy cannot verify the "
                "host's address and is refused"
            )
        raise ReadinessError(f"{self.host} connected to {peer}, which {reason}")


class _PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_PublicHTTPSConnection, req)


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The target is the endpoint's Location value: checked, never echoed.
        shown = f"the redirect target of {req.full_url}"
        if not newurl.startswith("https://"):
            raise ReadinessError(f"{req.full_url} redirected off HTTPS")
        check_host(newurl, shown=shown)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_PublicHTTPSHandler(), _HttpsOnlyRedirect())


def _fetch_once(url: str) -> bytes:
    """One bounded GET; every exception it raises is a ``ReadinessError``."""
    check_host(url)
    request = urllib.request.Request(url, method="GET")
    request.add_header("Accept", "application/json")
    try:
        with _opener().open(request, timeout=TIMEOUT_SECONDS) as response:
            status = getattr(response, "status", None)
            if status != 200:
                raise ReadinessError(f"GET {url} ended with HTTP {status}, not 200")
            body = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as error:
        raise ReadinessError(f"GET {url} failed with HTTP {error.code}") from error
    except urllib.error.URLError as error:
        if isinstance(error.reason, ReadinessError):
            raise error.reason from error
        raise ReadinessError(f"GET {url} failed: {error.reason}") from error
    except OSError as error:
        raise ReadinessError(f"GET {url} failed: {error}") from error
    if len(body) > MAX_BYTES:
        raise ReadinessError(f"GET {url} returned more than {MAX_BYTES} bytes")
    return body


def fetch(url: str, deadline: float = TIMEOUT_SECONDS) -> bytes:
    """GET ``url`` within one overall deadline, in seconds.

    urllib's ``timeout`` bounds each socket operation, not the request, so a
    server that trickles its body (or a chain of slow redirects) could hold
    the engine indefinitely. The fetch therefore runs on a daemon thread and
    the caller waits at most ``deadline`` for all of it; a fetch still running
    then is abandoned and reported as a failure.
    """
    if not url.startswith("https://"):
        raise ReadinessError(f"{url} is not an https:// URL")
    outcome: dict[str, object] = {}

    def run() -> None:
        try:
            outcome["body"] = _fetch_once(url)
        except ReadinessError as error:
            outcome["error"] = error
        except Exception as error:  # noqa: BLE001
            outcome["error"] = ReadinessError(f"GET {url} failed: {error}")

    started = time.monotonic()
    worker = threading.Thread(target=run, name="l9-readiness", daemon=True)
    worker.start()
    worker.join(deadline)
    if worker.is_alive():
        raise ReadinessError(
            f"GET {url} did not complete within {deadline:g} s "
            f"(waited {time.monotonic() - started:.1f} s)"
        )
    error = outcome.get("error")
    if isinstance(error, ReadinessError):
        raise error
    body = outcome.get("body")
    if not isinstance(body, bytes):
        raise ReadinessError(f"GET {url} produced no body")
    return body


def version_from(body: bytes, source: VersionSource) -> str:
    """The version string at ``source.field`` in a readiness document.

    Error text names the field and the reason only; neither the body nor the
    field's value is repeated, because both are the endpoint's untrusted output.
    """
    try:
        document = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ReadinessError(f"{source.url} did not return JSON") from error
    value: object = document
    for part in source.field.split("."):
        if not isinstance(value, dict) or part not in value:
            raise ReadinessError(f"{source.url} reports no {source.field}")
        value = value[part]
    if not isinstance(value, str):
        raise ReadinessError(f"{source.url} {source.field} is not a string")
    if not VERSION.match(value):
        raise ReadinessError(
            f"{source.url} {source.field} is not a MAJOR.MINOR.PATCH version"
        )
    return value


def deployed_version(source: VersionSource) -> str:
    return version_from(fetch(source.url), source)

"""``l9.deployed.v1``: a producer's release is now running in an environment.

l9-deploy sends it (``repository_dispatch``) after the post-deploy readiness
check passes. It is a *notification*, not an authority: the engine selects the
consumer bindings that follow that producer's deployed version
(``version_source.kind: deployed-readiness``), re-reads the readiness endpoint
each binding names, and acts only when the endpoint agrees with the event. A
payload the endpoint contradicts blocks; it is never taken on trust.

The scheduled readiness poll is the fallback path and uses the same resolver,
so an event that is lost changes only *when* a consumer converges, never
*what* it converges to.

Contract (``.l9/deployed-event.schema.json``)::

    event_type:     l9.deployed.v1
    client_payload: {source_kind: deployed, repository: <owner>/<name>,
                     version: <MAJOR.MINOR.PATCH>, tag: v<version>,
                     image_digest: sha256:<64 hex>, environment: <slug>}

``parse`` accepts the dispatch request body (``event_type``) and the webhook
GitHub delivers to the receiver (``action``), so a workflow can pass
``$GITHUB_EVENT_PATH`` unchanged.
"""

from __future__ import annotations

import json
import pathlib
import re
from dataclasses import dataclass

from .model import DEPLOYED_READINESS, Binding, Bindings

EVENT_TYPE = "l9.deployed.v1"
_PAYLOAD_KEYS = {
    "source_kind",
    "repository",
    "version",
    "tag",
    "image_digest",
    "environment",
}
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_ENVIRONMENT = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class EventInvalid(Exception):
    """The event cannot be trusted as an ``l9.deployed.v1`` notification."""


@dataclass(frozen=True)
class DeployedEvent:
    repository: str
    version: str
    tag: str
    image_digest: str
    environment: str

    def selects(self, binding: Binding) -> bool:
        source = binding.version_source
        if source is None or source.kind != DEPLOYED_READINESS:
            return False
        if binding.producer.lower() != self.repository.lower():
            return False
        return source.environment is None or source.environment == self.environment

    def select(self, bindings: Bindings) -> tuple[Binding, ...]:
        return tuple(binding for binding in bindings.bindings if self.selects(binding))


def _text(payload: dict, name: str, pattern: re.Pattern[str]) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not pattern.match(value):
        raise EventInvalid(f"client_payload.{name} is {value!r}")
    return value


def parse(document: object) -> DeployedEvent:
    if not isinstance(document, dict):
        raise EventInvalid("the event must be a JSON object")
    kind = document.get("event_type", document.get("action"))
    if kind != EVENT_TYPE:
        raise EventInvalid(f"event type is {kind!r}, not {EVENT_TYPE!r}")
    payload = document.get("client_payload")
    if not isinstance(payload, dict):
        raise EventInvalid("client_payload must be an object")
    unknown = sorted(set(payload) - _PAYLOAD_KEYS)
    missing = sorted(_PAYLOAD_KEYS - set(payload))
    if unknown or missing:
        raise EventInvalid(
            f"client_payload has unknown key(s) {unknown} / missing key(s) {missing}"
        )
    if payload.get("source_kind") != "deployed":
        raise EventInvalid(
            f"client_payload.source_kind is {payload.get('source_kind')!r}"
        )
    version = _text(payload, "version", _VERSION)
    tag = payload.get("tag")
    if tag != f"v{version}":
        raise EventInvalid(f"client_payload.tag is {tag!r}, not 'v{version}'")
    return DeployedEvent(
        repository=_text(payload, "repository", _REPO),
        version=version,
        tag=f"v{version}",
        image_digest=_text(payload, "image_digest", _DIGEST),
        environment=_text(payload, "environment", _ENVIRONMENT),
    )


def load(path: pathlib.Path) -> DeployedEvent:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise EventInvalid(f"{path} is not readable JSON: {error}") from error
    return parse(document)

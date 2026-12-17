"""Release evidence a contract binding derives beside its pin.

A contract pin often carries more than the version, revision and digest the
engine's fields move: a ``release_evidence`` block naming the artifact file,
the sdist and its digest, the annotated tag object, the publish run and the
build recipe at the release commit. Left to a person, those values go stale
on every bump while the fields beside them move, and the consumer's own proof
then fails on the half the engine did not write (Cursor-Governance #2174:
``release_evidence.artifact`` still named the previous wheel).

A binding declares each such value under ``evidence`` with the source it is
read from (``model.EVIDENCE_SOURCES``). ``derive`` reads every one from the
producer's release and either returns all of them or raises: a value with no
verifiable source is never guessed, and one value that cannot be established
blocks the whole proposal, so no pull request ever carries evidence for two
different releases.
"""

from __future__ import annotations

import fnmatch

from . import remote
from .model import Binding, Evidence
from .remote import ChannelHead, ReleaseIdentity


class EvidenceError(Exception):
    """A declared evidence value cannot be established from the release."""


def _file(
    binding: Binding, item: Evidence, identity: ReleaseIdentity
) -> tuple[str, str]:
    """The one published file ``item`` selects, proven an asset of the release."""
    pattern = item.match or binding.artifact
    assert pattern is not None  # model._check_evidence
    matches = sorted(
        name for name in identity.files if fnmatch.fnmatchcase(name, pattern)
    )
    if len(matches) != 1:
        raise EvidenceError(
            f"{item.path}: {pattern!r} matches {len(matches)} file(s) "
            f"{matches} the {identity.tag} release publishes a digest for"
        )
    name = matches[0]
    digest = identity.files[name]
    if name not in identity.assets:
        raise EvidenceError(
            f"{item.path}: {identity.tag} lists {name} with a digest but publishes "
            "no release asset of that name"
        )
    published = identity.assets[name]
    if published is not None and published != digest:
        raise EvidenceError(
            f"{item.path}: the {identity.tag} release asset {name} has sha256 "
            f"{published}, but the release's digest list says {digest}"
        )
    return name, digest


def _value(
    binding: Binding,
    item: Evidence,
    head: ChannelHead,
    identity: ReleaseIdentity,
    token: str | None,
) -> str | int:
    if item.source in ("file.name", "file.digest"):
        name, digest = _file(binding, item, identity)
        return name if item.source == "file.name" else digest
    if item.source == "tag.object":
        if head.object_sha is None:
            raise EvidenceError(
                f"{item.path}: {head.tag} is a lightweight tag, so there is no "
                "tag object to record"
            )
        return head.object_sha
    if item.source == "run.id":
        assert item.workflow is not None  # model._evidence
        try:
            return remote.workflow_run(
                binding.producer, item.workflow, identity.commit, head.tag, token
            )
        except remote.RemoteError as error:
            raise EvidenceError(f"{item.path}: {error}") from error
    assert item.template is not None  # model._evidence
    values = {
        "tag": head.tag,
        "commit": identity.commit,
        "version": identity.version,
        "channel": head.channel,
        "object": head.object_sha or identity.commit,
    }
    rendered = item.template
    for token_name, value in values.items():
        rendered = rendered.replace("{" + token_name + "}", value)
    return rendered


def derive(
    binding: Binding,
    head: ChannelHead,
    identity: ReleaseIdentity,
    token: str | None,
) -> dict[str, str | int]:
    """Every declared evidence value, by destination path, or ``EvidenceError``."""
    return {
        item.path: _value(binding, item, head, identity, token)
        for item in binding.evidence
    }

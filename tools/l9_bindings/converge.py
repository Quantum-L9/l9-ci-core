"""Converge every declared binding onto its channel head.

``plan`` answers one question per binding: does what this consumer pins equal
what the producer last released in that channel? ``converge`` acts on the
answer, under the policy the binding declares:

* ``library``  — run the declared refresh, commit, open a pull request, and
  enable auto-merge only when the binding says so. The consumer's own required
  checks remain the gate.
* ``contract`` — rewrite the declared fields, open a pull request, never
  auto-merge. The proof workflow the binding names is the gate, and it runs in
  the consumer against the consumer's code. A contract may also declare the
  library triple (lock, package, refresh) when a manifest and lock carry the
  same release: the refresh runs and is read back first, then the fields are
  rewritten, on one branch in one commit, and a stale lock is drift.
* ``deployed`` — no pull request exists to open. ``l9-deploy`` owns the
  environment, and pretending otherwise would make a rollback require a source
  change. The engine's whole job is to ask for the deployment: it proves the
  producer published an ``l9.deployment-request/v2`` with the release
  (``dispatch.py``), re-binds it to this binding's environment and dispatches
  ``l9.release.requested.v2``. A release with no published request stays
  ``delegated`` and says so; emission is opt-in (``converge --dispatch``), so a
  ``plan`` can never deploy.
* ``core-ref`` — move every Core pin in one listed consumer workflow to the
  revision Core main qualified (``core_ref.py``): only consumers and surfaces
  Core's release plane names, one SHA per file, only that file changed;
  auto-merged by default through the MC-A545 gate.
* ``workflow-env`` — move every declared workflow ``env:`` key to the release
  commit or tag (``workflow_env.py``): all keys of the binding in one commit
  and one pull request, only those files changed; auto-merged by default
  through the MC-A545 gate.
* ``workflow-ref`` — move one non-Core reusable-workflow ``uses:`` pin and its
  same-revision input, if it passes one, to the producer branch head observed
  at converge time, or to the commit that last changed the called file
  (``workflow_ref.py``): only edges Core's policy admits, all values in one
  commit, only that file changed. ``also`` adds further calls of that file,
  moved in the same commit.

A blocked binding is never a silent pass: an unreachable producer, a channel
with no release, a release whose identity disagrees with its tag, or a lock
that cannot be read all stop that binding and say why.
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from . import apply as writer
from . import core_ref, defaults, root_files
from . import dispatch as broker
from . import event as events
from . import evidence as release_evidence
from . import locks, model, private_producer, readiness, remote, standard_release
from . import vendored, workflow_env, workflow_ref
from .model import Binding, Bindings
from .remote import (
    API,
    ChannelHead,
    ReleaseIdentity,
    RemoteError,
    channel_head,
    fetch_identity,
)

CONVERGED = "converged"
DRIFTED = "drifted"
PROPOSED = "proposed"
#: An open proposal nothing will ever prove on its head: the default branch
#: requires no check and no workflow ran there (``_Unproven``). Never merged,
#: never waited on, and no failure of the run: the remedy is the consumer's.
UNPROVEN = "unproven"
#: The engine merged its own open proposal: the binding is converged on main.
MERGED = "merged"
BLOCKED = "blocked"
#: A declared binding the closed schema refused (BINDING-ISOLATE): reported by
#: name and reason, never acted on, and the run exits 2 like a blocked one.
INVALID = "invalid"
DELEGATED = "delegated"
REQUESTED = "requested"
#: Direct delivery: the engine wrote the change as one commit on the consumer's
#: default branch (no branch, no pull request): the binding is converged there.
DELIVERED = "delivered"

#: Delivery modes (``defaults.delivery``, ``.l9/binding-defaults.yaml``).
DIRECT = "direct"
PULL = "pull"
#: How often a direct delivery re-reads, re-plans and retries when the default
#: branch moved under it. It never forces.
DIRECT_ATTEMPTS = 3
#: Ends every direct delivery's subject: the consumer runs no CI for a pin move.
SKIP_CI = "[skip ci]"

# The engine authors its own commits, so it carries the identity to make them.
# A hosted runner has no ``user.email`` configured, and inheriting one would
# attribute a machine-generated lock refresh to whoever happens to own the
# host. ``core <core@invalid>`` is the identity the org's workflows already use.
IDENTITY = ("-c", "user.name=core", "-c", "user.email=core@invalid")

#: The environment variable binding-converge.yml sets to the read-only token it
#: mints for exactly the admitted workflow-ref producers (contents: read).
PRODUCER_TOKEN_VARIABLE = "L9_PRODUCER_READ_TOKEN"


@dataclass(frozen=True)
class Verdict:
    binding: Binding
    state: str
    detail: str
    current: str | None = None
    target: str | None = None
    head: ChannelHead | None = None
    identity: ReleaseIdentity | None = None
    request: dict[str, object] | None = None
    #: contract only: the declared release evidence derived from the release
    #: this verdict targets, by destination path (``evidence.derive``).
    evidence: dict[str, str | int] | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.binding.id,
            "producer": self.binding.producer,
            "channel": self.binding.channel,
            "class": self.binding.klass,
            "state": self.state,
            "current": self.current,
            "target": self.target,
            "tag": self.head.tag if self.head else None,
            "commit": self.identity.commit if self.identity else None,
            "environment": self.binding.environment,
            "request_id": (self.request or {}).get("request_id"),
            "detail": self.detail,
        }


def _satisfied(pinned: str | None, identity: ReleaseIdentity) -> bool:
    """Whether a lock's pin is the release the channel resolves to.

    A lock names one or the other. An index lock records the version; a uv
    ``git`` source and a hash-locked requirements file that follows a git
    channel record the commit it resolved to. Both are the same claim — "this
    is the release at the channel head" — but a recorded commit is compared
    only with the release commit: a pre-release commit can already declare the
    release's version, and calling it converged would freeze the consumer on a
    commit the release does not name.
    """
    if pinned is None:
        return False
    if locks.is_commit(pinned):
        return pinned == identity.commit
    return pinned == identity.version


def _target(
    binding: Binding, token: str | None, expected_version: str | None
) -> tuple[ChannelHead | None, str]:
    """The release this binding must pin, and why when there is none.

    Without a version source it is the channel head, as it always was. With a
    ``deployed-readiness`` source it is exactly the release whose version the
    readiness endpoint reports — never the channel head, even when that is
    newer, and never anything when the endpoint, its field or the release
    cannot be established. ``expected_version`` is the version an
    ``l9.deployed.v1`` event claims; the endpoint must agree with it.

    The text of a failure names the endpoint, the field and the reason, never
    the field's value: it is the endpoint's output, and only a resolved release
    (whose identity the producer's tag proves) is reported as a version.
    """
    source = binding.version_source
    if source is None:
        head = channel_head(binding.producer, binding.channel, token)
        return head, "the channel holds no release"
    deployed = readiness.deployed_version(source)
    if expected_version is not None and deployed != expected_version:
        raise readiness.ReadinessError(
            f"the {events.EVENT_TYPE} event says {expected_version} is "
            f"deployed, but {source.url} {source.field} reports a different version"
        )
    head = remote.release_at(binding.producer, binding.channel, deployed, token)
    return head, (
        f"{binding.producer} channel {binding.channel} holds no release for the "
        f"version {source.url} reports in {source.field}"
    )


def _evaluate_deployed(
    binding: Binding, head: ChannelHead, identity: ReleaseIdentity, token: str | None
) -> Verdict:
    body = remote.release_asset(binding.producer, head.tag, broker.REQUEST_ASSET, token)
    if body is None:
        return Verdict(
            binding,
            DELEGATED,
            f"environment {binding.environment} is owned by l9-deploy; "
            f"{head.tag} publishes no {broker.REQUEST_ASSET}, so there is "
            "no request to dispatch",
            target=identity.version,
            head=head,
            identity=identity,
        )
    try:
        document = json.loads(body)
        broker.validate(document, producer=binding.producer, commit=identity.commit)
    except (json.JSONDecodeError, broker.DispatchError) as error:
        return Verdict(
            binding,
            BLOCKED,
            f"{head.tag} {broker.REQUEST_ASSET} is not a request this "
            f"release can prove: {error}",
            target=identity.version,
            head=head,
            identity=identity,
        )
    return Verdict(
        binding,
        DELEGATED,
        f"environment {binding.environment} is owned by l9-deploy; "
        f"{head.tag} publishes a valid {broker.REQUEST_ASSET} "
        "(dispatch is opt-in: converge --dispatch)",
        target=identity.version,
        head=head,
        identity=identity,
        request=document,
    )


def _evaluate_library(
    binding: Binding,
    workspace: pathlib.Path,
    head: ChannelHead,
    identity: ReleaseIdentity,
) -> Verdict:
    if binding.lock is None or binding.package is None:
        return Verdict(binding, BLOCKED, "the binding names no lock")
    current = locks.pinned(workspace, binding.lock, binding.package)
    if _satisfied(current, identity):
        return Verdict(
            binding,
            CONVERGED,
            f"{binding.lock} pins {binding.package} {current}",
            current=current,
            target=identity.version,
            head=head,
            identity=identity,
        )
    return Verdict(
        binding,
        DRIFTED,
        f"{binding.lock} pins {current or 'nothing'}, {head.tag} is {identity.version}",
        current=current,
        target=identity.version,
        head=head,
        identity=identity,
    )


def _field_drift(
    binding: Binding, document: dict[str, Any], name: str, expected: str
) -> tuple[str | None, str | None]:
    """The first pinned value of a field, and the drifting path when one differs."""
    entry = binding.fields.get(name)
    first: str | None = None
    if entry is None:
        return None, None
    for path in entry.paths:
        pinned = str(writer.get_dotted(document, path))
        first = first or pinned
        if pinned != expected:
            return pinned, path
    return first, None


def _evaluate_contract(
    binding: Binding,
    workspace: pathlib.Path,
    head: ChannelHead,
    identity: ReleaseIdentity,
    token: str | None = None,
) -> Verdict:
    if binding.file is None:
        return Verdict(binding, BLOCKED, "the binding names no file")
    document = writer.read_document(workspace / binding.file)
    # Declared release evidence moves with the pin, so it is derived from the
    # target release before anything is judged: a value the release cannot
    # establish raises EvidenceError (-> BLOCKED in ``evaluate``) rather than
    # proposing a pin whose evidence still names the previous release.
    derived = (
        release_evidence.derive(binding, head, identity, token)
        if binding.evidence
        else None
    )

    def drifted(detail: str, current: str | None) -> Verdict:
        # A pinned digest moves with the version and revision in the same
        # proposal, so the release must attest it before anything is proposed:
        # a release without it blocks here (ApplyError -> BLOCKED in
        # ``evaluate``) instead of proposing a pin whose digest names the
        # previous release.
        if "digest" in binding.fields:
            writer.digest_for(binding, identity.files, identity.attestations)
        return Verdict(
            binding,
            DRIFTED,
            detail,
            current=current,
            target=identity.version,
            head=head,
            identity=identity,
            evidence=derived,
        )

    current_version, path = _field_drift(binding, document, "version", identity.version)
    if path is not None:
        return drifted(
            f"{binding.file} {path} pins {current_version}, "
            f"{head.tag} is {identity.version}",
            current_version,
        )
    current_revision, path = _field_drift(
        binding, document, "revision", identity.commit
    )
    if path is not None:
        return drifted(
            f"{binding.file} {path} pins {(current_revision or '')[:8]}, "
            f"but {head.tag} peels to {identity.commit[:8]}",
            current_version,
        )
    if binding.lock is not None and binding.package is not None:
        # A coupled contract: the document can name the release while the
        # lock that installs it still pins the previous one. That is drift,
        # never convergence.
        locked = locks.pinned(workspace, binding.lock, binding.package)
        if not _satisfied(locked, identity):
            return drifted(
                f"{binding.lock} pins {binding.package} {locked or 'nothing'}, "
                f"{head.tag} is {identity.version}",
                current_version,
            )
    for path, value in (derived or {}).items():
        # The pin names the release but its evidence does not (a bump made by
        # hand, or before the binding declared evidence): drift, never
        # convergence, so the next run writes the evidence.
        pinned = writer.get_dotted(document, path)
        if pinned != value:
            return drifted(
                f"{binding.file} {path} records {pinned!r}, but {head.tag} "
                f"evidences {value!r}",
                current_version,
            )
    return Verdict(
        binding,
        CONVERGED,
        f"{binding.file} pins {current_version} at {current_revision}",
        current=current_version,
        target=identity.version,
        head=head,
        identity=identity,
        evidence=derived,
    )


def _evaluate_core_ref(
    binding: Binding, workspace: pathlib.Path, consumer: str | None
) -> Verdict:
    """Compare a workflow's Core pins with the revision Core main qualified.

    The narrowing and the workflow's own pins are checked before Core is read,
    so a binding Core may not move is blocked without a network call.
    """
    if consumer is None:
        return Verdict(binding, BLOCKED, "a core-ref binding needs its consumer")
    surfaces = core_ref.narrowing(consumer, binding)
    found = core_ref.edges(workspace, binding, surfaces)
    # Forward only: every pin the workflow carries must be an ancestor of the
    # qualified revision, or the binding blocks (core_ref.qualified_revision).
    # An engine caller additionally needs a revision whose own release plane
    # enrolls it (core_ref._require_caller_capability): never a downgrade.
    caller = (
        (consumer, binding.file)
        if binding.file is not None and core_ref.engine_caller(consumer, binding)
        else None
    )
    qualified = core_ref.qualified_revision(
        current=tuple(sorted({reference for _, _, reference in found})),
        caller=caller,
    )
    revision = qualified.revision
    tag = f"{core_ref.QUALIFIED_WORKFLOW}@{core_ref.QUALIFIED_BRANCH}"
    head = ChannelHead(
        channel=binding.channel,
        tag=tag,
        version=revision,
        commit=revision,
        object_sha=None,
    )
    identity = ReleaseIdentity(
        repository=binding.producer,
        channel=binding.channel,
        tag=tag,
        version=revision,
        commit=revision,
        files={},
        source=model.CORE_QUALIFIED,
        release_url=None,
    )
    pinned = sorted({reference for _, _, reference in found})
    current = ",".join(pinned)
    stale = [
        (number, reference) for number, _, reference in found if reference != revision
    ]
    if not stale:
        return Verdict(
            binding,
            CONVERGED,
            f"{binding.file} pins all {len(found)} Core reference(s) at "
            f"{revision[:12]}, the revision Core main {qualified.main[:12]} qualified",
            current=current,
            target=revision,
            head=head,
            identity=identity,
        )
    number, reference = stale[0]
    return Verdict(
        binding,
        DRIFTED,
        f"{binding.file}:{number} pins Core at {reference[:12]}; Core main "
        f"{qualified.main[:12]} qualified {revision[:12]} "
        f"({len(stale)} of {len(found)} pin(s) differ)",
        current=current,
        target=revision,
        head=head,
        identity=identity,
    )


def _core_self_identity(
    binding: Binding, revision: str
) -> tuple[ChannelHead, ReleaseIdentity]:
    tag = f"{core_ref.QUALIFIED_BRANCH}@{revision[:12]}"
    head = ChannelHead(
        channel=binding.channel,
        tag=tag,
        version=revision,
        commit=revision,
        object_sha=None,
    )
    identity = ReleaseIdentity(
        repository=binding.producer,
        channel=binding.channel,
        tag=tag,
        version=revision,
        commit=revision,
        files={},
        source=model.CORE_CANDIDATE,
        release_url=None,
    )
    return head, identity


def _evaluate_core_self(
    binding: Binding, workspace: pathlib.Path, consumer: str | None
) -> Verdict:
    """Compare Core's own pins with the Core main commit checked out.

    Drifted only when the fleet would run something different at the
    checkout than at the revision Core's pins name (``core_ref.self_candidate``:
    self-pin SHAs masked, documentation and tests excluded), or when a
    self-pinned workflow disagrees with ``org-ci.yml``. The move itself goes
    through a pull request whose promotion canary qualifies it (AGENTS.md §84).
    """
    if consumer is None or consumer.lower() != model.CORE_REPOSITORY.lower():
        return Verdict(
            binding,
            BLOCKED,
            f"a core-self binding moves {model.CORE_REPOSITORY}'s own pins only",
        )
    state = core_ref.self_candidate(workspace)
    head, identity = _core_self_identity(binding, state.candidate)
    if not state.changed and not state.stale:
        return Verdict(
            binding,
            CONVERGED,
            f"Core's self-pins name {state.current[:12]}; main "
            f"{state.candidate[:12]} changes no runtime path since (documentation, "
            "tests and self-pin SHAs do not count)",
            current=state.current,
            target=state.current,
            head=head,
            identity=identity,
        )
    reasons = []
    if state.changed:
        shown = ", ".join(state.changed[:5])
        more = len(state.changed) - 5
        reasons.append(
            f"{len(state.changed)} runtime path(s) changed since "
            f"{state.current[:12]} ({shown}{f', +{more} more' if more > 0 else ''})"
        )
    if state.stale:
        reasons.append(f"{', '.join(state.stale)} do not pin {state.current[:12]}")
    return Verdict(
        binding,
        DRIFTED,
        f"Core's self-pins name {state.current[:12]}; candidate main "
        f"{state.candidate[:12]}: " + "; ".join(reasons),
        current=state.current,
        target=state.candidate,
        head=head,
        identity=identity,
    )


def _evaluate_workflow_env(
    binding: Binding,
    workspace: pathlib.Path,
    token: str | None,
    expected_version: str | None,
) -> Verdict:
    """Compare the declared env keys with the release the source qualifies.

    The keys are located and checked before any producer is read, so a missing
    key, a value out of form or a conflicting occurrence blocks without a
    network call.
    """
    found = workflow_env.occurrences(workspace, binding)
    current = found[0].value
    source = binding.version_source
    if source is not None and source.kind == model.CORE_QUALIFIED:
        # Forward only, as for core-ref: the current pin must be an ancestor
        # of the qualified revision (core_ref.qualified_revision).
        qualified = core_ref.qualified_revision(current=(current,))
        revision = qualified.revision
        tag = f"{core_ref.QUALIFIED_WORKFLOW}@{core_ref.QUALIFIED_BRANCH}"
        head = ChannelHead(
            channel=binding.channel,
            tag=tag,
            version=revision,
            commit=revision,
            object_sha=None,
        )
        identity = ReleaseIdentity(
            repository=binding.producer,
            channel=binding.channel,
            tag=tag,
            version=revision,
            commit=revision,
            files={},
            source=model.CORE_QUALIFIED,
            release_url=None,
        )
        target = revision
        origin = f"the revision Core main {qualified.main[:12]} qualified"
    else:
        resolved, absent = _target(binding, token, expected_version)
        if resolved is None:
            return Verdict(binding, BLOCKED, absent, current=current)
        head = resolved
        identity = fetch_identity(binding.producer, head, token)
        target = workflow_env.value_for(binding, head.tag, identity.commit)
        if current != target:
            workflow_env.place(
                binding,
                current,
                head.key,
                token,
                forward_only=source is None,
            )
        origin = f"{head.tag}"
    keys = ", ".join(occurrence.target.label for occurrence in found)
    if current == target:
        return Verdict(
            binding,
            CONVERGED,
            f"{keys} pin {current}, {origin}",
            current=current,
            target=target,
            head=head,
            identity=identity,
        )
    return Verdict(
        binding,
        DRIFTED,
        f"{keys} pin {current}; {origin} is {target}",
        current=current,
        target=target,
        head=head,
        identity=identity,
    )


def _evaluate_workflow_ref(
    binding: Binding,
    workspace: pathlib.Path,
    consumer: str | None,
    producer_token: str | None,
) -> Verdict:
    """Compare a job's producer pin with the revision its source names now.

    A binding with ``also`` compares the pin of each of its jobs, and is converged
    only when every one is there.

    That is the producer branch's head (``producer-head``), or the commit of
    that branch that last changed the called file (``callee-last-change``).

    Admission and the pin pair are checked before the producer is read, so an
    edge Core does not admit, or a pair that disagrees, blocks offline.

    The producer is read with ``producer_token`` alone: the read-only token
    binding-converge.yml mints for exactly the admitted producers
    (``L9_PRODUCER_READ_TOKEN``). The consumer's write token is never offered
    to the producer; without a producer token the read is anonymous, which
    reaches a public producer and fails closed (``blocked``) on a private one.
    """
    if consumer is None:
        return Verdict(binding, BLOCKED, "a workflow-ref binding needs its consumer")
    workflow_ref.admitted(consumer, binding)
    pin = workflow_ref.locate(workspace, binding)
    source = binding.version_source
    assert source is not None and binding.call is not None
    tag = f"refs/heads/{source.branch}"
    follows_file = source.kind == model.CALLEE_LAST_CHANGE
    if follows_file:
        found = workflow_ref.last_change(binding, pin.revision, producer_token)
        observed, held = found.target, found.held
        seen = f"{binding.producer} {tag} last changed {binding.call.workflow} at "
        seen += observed
    else:
        observed = workflow_ref.observe(binding, producer_token)
        held = all(each.revision == observed for each in pin.calls)
        seen = f"{binding.producer} {tag} observed at {observed}"
    head = ChannelHead(binding.channel, tag, observed, observed, None)
    identity = ReleaseIdentity(
        repository=binding.producer,
        channel=binding.channel,
        tag=tag,
        version=observed,
        commit=observed,
        files={},
        source=source.kind,
        release_url=None,
    )
    calls = [
        (f"{binding.file}:{each.line} jobs.{call.job}", call, each.revision)
        for call, each in zip(binding.calls, pin.calls, strict=True)
    ]
    if held:
        pinned = ", ".join(
            f"{where} pins {revision[:12]}"
            if call.input is None
            else f"{where} and with.{call.input} pin {revision[:12]}"
            for where, call, revision in calls
        )
        same = "" if pin.revision == observed else ", where that file is the same"
        return Verdict(
            binding,
            CONVERGED,
            f"{pinned}{same}; {seen}",
            current=pin.revision,
            target=observed,
            head=head,
            identity=identity,
        )
    if not follows_file:
        workflow_ref.all_forward(binding, pin, observed, producer_token)
    pinned = ", ".join(f"{where} pins {revision[:12]}" for where, _, revision in calls)
    return Verdict(
        binding,
        DRIFTED,
        f"{pinned}; {seen}",
        # With several calls, the first one behind: another may be there already.
        current=next(
            (revision for *_, revision in calls if revision != observed), pin.revision
        ),
        target=observed,
        head=head,
        identity=identity,
    )


def _evaluate_vendored(
    binding: Binding, workspace: pathlib.Path, producer_token: str | None
) -> Verdict:
    """Compare the consumer's copied files with the producer's branch.

    The target is the producer commit that last changed any of them, not the
    branch head, so an unrelated producer commit is not drift. The producer is
    read with ``producer_token`` alone (or anonymously), as for a workflow-ref:
    the consumer's write token is never offered to it.
    """
    with vendored.producer(binding, producer_token) as clone:
        found = vendored.compare(workspace, binding, clone)
    tag = f"refs/heads/{binding.channel}"
    head = ChannelHead(binding.channel, tag, found.target, found.target, None)
    identity = ReleaseIdentity(
        repository=binding.producer,
        channel=binding.channel,
        tag=tag,
        version=found.target,
        commit=found.target,
        files={},
        source=model.PRODUCER_HEAD,
        release_url=None,
    )
    at = f"{binding.producer} {binding.channel} at {found.target[:12]}"
    return Verdict(
        binding,
        DRIFTED if found.behind else CONVERGED,
        f"{', '.join(found.behind)} behind {at}"
        if found.behind
        else f"{len(binding.paths)} copied path(s) equal {at}",
        current=found.current,
        target=found.target,
        head=head,
        identity=identity,
    )


def evaluate(
    binding: Binding,
    workspace: pathlib.Path,
    token: str | None,
    *,
    expected_version: str | None = None,
    consumer: str | None = None,
    producer_token: str | None = None,
) -> Verdict:
    if binding.klass == model.CORE_REF:
        try:
            return _evaluate_core_ref(binding, workspace, consumer)
        except core_ref.CoreRefError as error:
            return Verdict(binding, BLOCKED, str(error))
    if binding.klass == model.CORE_SELF:
        try:
            return _evaluate_core_self(binding, workspace, consumer)
        except core_ref.CoreRefError as error:
            return Verdict(binding, BLOCKED, str(error))
    if binding.klass == model.VENDORED:
        try:
            return _evaluate_vendored(binding, workspace, producer_token)
        except vendored.VendoredError as error:
            return Verdict(binding, BLOCKED, str(error))
    if binding.klass == model.WORKFLOW_REF:
        try:
            return _evaluate_workflow_ref(binding, workspace, consumer, producer_token)
        except workflow_ref.WorkflowRefError as error:
            return Verdict(binding, BLOCKED, str(error))
    if binding.klass == model.WORKFLOW_ENV:
        try:
            return _evaluate_workflow_env(binding, workspace, token, expected_version)
        except (
            workflow_env.WorkflowEnvError,
            core_ref.CoreRefError,
            RemoteError,
            readiness.ReadinessError,
        ) as error:
            return Verdict(binding, BLOCKED, str(error))
    # A private producer Core admits for this consumer is read with the producer
    # read token alone; the consumer's own token is scoped to the consumer and
    # would find nothing there. Every other producer is read as before.
    try:
        if private_producer.admitted(consumer, binding.producer):
            token = producer_token
    except private_producer.PolicyInvalid as error:
        return Verdict(binding, BLOCKED, str(error))
    try:
        head, absent = _target(binding, token, expected_version)
        if head is None:
            return Verdict(binding, BLOCKED, absent)
        identity = fetch_identity(binding.producer, head, token)
        if binding.klass == "deployed":
            return _evaluate_deployed(binding, head, identity, token)
        if binding.klass == "library":
            return _evaluate_library(binding, workspace, head, identity)
        return _evaluate_contract(binding, workspace, head, identity, token)
    except (
        RemoteError,
        readiness.ReadinessError,
        broker.DispatchError,
        locks.LockUnreadable,
        writer.ApplyError,
        release_evidence.EvidenceError,
    ) as error:
        return Verdict(binding, BLOCKED, str(error))


def _values(verdict: Verdict) -> dict[str, str]:
    assert verdict.head is not None and verdict.identity is not None
    head, identity = verdict.head, verdict.identity
    values = {
        "version": identity.version,
        "revision": identity.commit,
        "commit": identity.commit,
        "tag": head.tag,
        "channel": head.channel,
        "object": head.object_sha or identity.commit,
    }
    # The digest is resolved only where the document pins one. A library
    # binding names no digest, and a producer whose release publishes no
    # artifact (a tag with no release object) has none to resolve; requiring
    # one would block a lock-only converge on a fact it never reads. A
    # declared digest field still fails closed: ``rewrite`` refuses a field
    # with no resolved value.
    if "digest" in verdict.binding.fields:
        values["digest"] = writer.digest_for(
            verdict.binding, identity.files, identity.attestations
        )
    return values


def _git(workspace: pathlib.Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", *arguments], cwd=workspace, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise writer.ApplyError(
            f"git {' '.join(arguments)} failed with {result.returncode}: "
            f"{(result.stderr or result.stdout).strip()[:800]}"
        )
    return result.stdout.strip()


@dataclass(frozen=True)
class _Start:
    """The commit a run's proposals branch from, and what was uncommitted then."""

    commit: str
    dirty: str


def _start(workspace: pathlib.Path) -> _Start:
    commit = _git(workspace, "rev-parse", "--verify", "HEAD")
    # Whether the tree is dirty is whether git reports anything at all. The
    # summary keeps git's own status lines whole: ``_git`` strips the output,
    # which eats the leading space of a first `` M x`` line, so slicing a
    # fixed prefix off it could leave an empty summary and read a dirty tree
    # as clean (and ``--discard-changes`` would then destroy that change).
    status = _git(workspace, "status", "--porcelain")
    dirty = "; ".join(line.strip() for line in status.splitlines()[:5])
    return _Start(commit, dirty)


def _request(
    method: str, url: str, token: str, payload: dict | None = None
) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    request.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
            return response.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as error:
        raise writer.ApplyError(
            f"{method} {url} failed with HTTP {error.code}: "
            f"{remote.error_text(error)[:400]}"
        ) from error
    except urllib.error.URLError as error:
        raise writer.ApplyError(f"{method} {url} failed: {error.reason}") from error
    except remote.LOST as error:
        raise writer.ApplyError(f"{method} {url} failed: {error!r}") from error
    except ValueError as error:
        raise writer.ApplyError(f"{method} {url} sent no JSON: {error}") from error


def _core_ref_consistency(verdicts: list[Verdict]) -> list[Verdict]:
    """MC-A545 (b): a consumer's core-ref pins move together, to one revision.

    With more than one core-ref binding, a move that would leave the
    consumer's Core pins split or unequal is refused (every drifted core-ref
    binding is blocked, so nothing is proposed): when a sibling is blocked or
    held out of proposing (``auto_pr: false``), or when the bindings target
    different revisions. Grouping (``_core_ref_groups``) already puts every
    drifted binding with one target in a single proposal.
    """
    refs = [p for p, v in enumerate(verdicts) if v.binding.klass == model.CORE_REF]
    drifted = [p for p in refs if verdicts[p].state == DRIFTED]
    if len(refs) < 2 or not drifted:
        return verdicts
    blocked = [verdicts[p].binding.id for p in refs if verdicts[p].state == BLOCKED]
    held = [p for p in drifted if not verdicts[p].binding.policy.auto_pr]
    targets = sorted(
        {
            verdicts[p].identity.commit  # type: ignore[union-attr]
            for p in refs
            if verdicts[p].state in (DRIFTED, CONVERGED) and verdicts[p].identity
        }
    )
    reason = None
    if blocked:
        reason = (
            f"core-ref pins move together or not at all: {', '.join(blocked)} is "
            "blocked, so this move would split the consumer's Core pins"
        )
    elif held and len(held) != len(drifted):
        reason = (
            "core-ref pins move together or not at all: "
            f"{', '.join(verdicts[p].binding.id for p in held)} opens no proposal "
            "(auto_pr: false), so this move would split the consumer's Core pins"
        )
    elif len(targets) > 1:
        reason = (
            "core-ref bindings target unequal Core revisions "
            f"({', '.join(t[:12] for t in targets)}); unequal pins are refused"
        )
    if reason is None:
        return verdicts
    out = list(verdicts)
    for p in drifted:
        v = out[p]
        out[p] = Verdict(
            v.binding,
            BLOCKED,
            reason,
            current=v.current,
            target=v.target,
            head=v.head,
            identity=v.identity,
        )
    return out


def _core_ref_proof(
    workspace: pathlib.Path, core_refs: Sequence[Binding], revision: str
) -> list[str]:
    """Every Core pin of every core-ref binding equals ``revision``; else raise.

    Returns the proof lines for the pull request body.
    """
    lines = [f"Consistency proof: every Core pin equals `{revision}`."]
    unequal: list[str] = []
    for binding in core_refs:
        try:
            found = core_ref.pins(workspace, binding)
        except core_ref.CoreRefError as error:
            raise writer.ApplyError(str(error)) from error
        for number, surface, value in found:
            lines.append(f"- `{binding.file}:{number}` {surface} `{value}`")
            if value != revision:
                unequal.append(f"{binding.file}:{number} pins {value}")
    if unequal:
        raise writer.ApplyError(
            "core-ref pins would be unequal after this move ("
            + "; ".join(unequal)
            + "); unequal pins are refused"
        )
    return lines


def _body(
    verdict: Verdict,
    before: dict[str, str],
    after: dict[str, str],
    proof: Sequence[str] = (),
) -> str:
    binding = verdict.binding
    identity = verdict.identity
    assert identity is not None and verdict.head is not None
    lines = [
        f"`{binding.id}` is declared in `.l9/bindings.yaml` as a "
        f"**{binding.klass}** binding on `{binding.producer}` channel "
        f"`{binding.channel}`.",
        "",
        "| | before | after |",
        "|---|---|---|",
    ]
    for name in sorted(after):
        lines.append(f"| `{name}` | `{before.get(name, '')}` | `{after[name]}` |")
    lines += [
        "",
        f"- Release: `{verdict.head.tag}` at `{identity.commit}` "
        f"({identity.source} identity)",
        f"- Release URL: {identity.release_url or 'not published as a release'}",
        f"- Policy: auto_merge={str(binding.policy.auto_merge).lower()}, "
        f"requires_proof={str(binding.policy.requires_proof).lower()}",
    ]
    if binding.proof:
        lines.append(f"- Proof: `{binding.proof}` must be green before merge")
    if proof:
        lines += ["", *proof]
    if identity.files:
        lines += ["", "```text"]
        lines += [
            f"{digest}  {name}" for name, digest in sorted(identity.files.items())
        ]
        lines.append("```")
    lines += [
        "",
        "_Opened by `tools/l9_bindings` (binding-converge). "
        "Every field above is derived from the release, not typed._",
    ]
    return "\n".join(lines)


def _open_pull(repository: str, token: str, branch: str) -> dict | None:
    """The open pull request whose head is ``branch`` in ``repository``, if any."""
    owner = repository.split("/")[0]
    status, existing = _request(
        "GET",
        f"{API}/repos/{repository}/pulls?state=open&head={owner}:{branch}",
        token,
    )
    if status == 200 and isinstance(existing, list) and existing:
        return existing[0]
    return None


#: The branch every proposal targets (``_pr``'s base).
_BASE = "main"


def _only_changed(workspace: pathlib.Path, binding: Binding, allowed: set[str]) -> None:
    """Raise unless the tree differs from HEAD in ``allowed`` files only."""
    # Path listings, not porcelain: `_git` strips its output, which would eat
    # the first porcelain line's status column.
    changed = set(_git(workspace, "diff", "--name-only", "HEAD").splitlines()) | set(
        _git(workspace, "ls-files", "--others", "--exclude-standard").splitlines()
    )
    if changed - allowed:
        raise writer.ApplyError(
            f"binding {binding.id}: the pin rewrite changed "
            f"{sorted(changed - allowed)}, not only {sorted(allowed)}"
        )


def _declared_files(binding: Binding) -> set[str]:
    """The files a library or contract binding declares it writes.

    Its lock, the one manifest beside the lock and a contract's document. The
    manifest follows the lock's kind (``locks.kind``): ``pyproject.toml`` for a
    uv or requirements lock (``writer.pin_manifest`` moves a library's manifest
    pin there; a contract's refresh owns its own manifest pins), and
    ``package.json`` for an npm lock, whose refresh rewrites the dependency
    range in the manifest together with the lock (F-680-4). Never both. A
    direct commit lands with no pull request and no CI, so it may change
    nothing else (core-ref, workflow-env and workflow-ref are confined the
    same way in ``_write_change``).
    """
    declared: set[str] = set()
    if binding.lock:
        lock = pathlib.PurePosixPath(binding.lock)
        manifest = (
            "package.json"
            if locks.kind(pathlib.Path(lock.name)) == "npm"
            else "pyproject.toml"
        )
        declared.add(lock.as_posix())
        declared.add((lock.parent / manifest).as_posix())
    if binding.file:
        declared.add(pathlib.PurePosixPath(binding.file).as_posix())
    return declared


def _confine_direct(workspace: pathlib.Path, binding: Binding) -> None:
    """Raise unless a direct library or contract write changed only its
    declared files. A library or contract runs a declared refresh command; on
    the pull path a reviewer and CI saw whatever else it wrote. Direct
    delivery has neither, so it commits only the declared files."""
    if binding.klass in ("library", "contract"):
        _only_changed(workspace, binding, _declared_files(binding))


def _core_ref_groups(verdicts: list[Verdict]) -> dict[int, list[int]]:
    """Leading position -> the other positions it proposes with.

    A consumer's Core pins move to one qualified revision, and a consumer may
    require them equal across workflows (Constellation.Gate's
    test_release_scan_proof_workflow asserts the release-scan proof pins the
    revision l9-release.yml pins). One proposal per core-ref binding left each
    pull request failing that invariant alone (Gate #141 / #142). So every
    drifted core-ref binding with the same target is proposed in one commit
    and one pull request, led by the first; a lone binding is unchanged.
    """
    by_target: dict[str, list[int]] = {}
    for position, verdict in enumerate(verdicts):
        if (
            verdict.state == DRIFTED
            and verdict.binding.klass == model.CORE_REF
            and verdict.binding.policy.auto_pr
            and verdict.identity is not None
        ):
            by_target.setdefault(verdict.identity.commit, []).append(position)
    return {
        positions[0]: positions[1:]
        for positions in by_target.values()
        if len(positions) > 1
    }


def _mirror(
    verdicts: list[Verdict], positions: list[int], state: str, detail: str
) -> None:
    """Give each grouped binding the outcome its group's proposal reached."""
    for position in positions:
        verdict = verdicts[position]
        verdicts[position] = Verdict(
            verdict.binding,
            state,
            detail,
            current=verdict.current,
            target=verdict.target,
            head=verdict.head,
            identity=verdict.identity,
        )


def _live_main_converged(
    workspace: pathlib.Path,
    verdict: Verdict,
    token: str,
    consumer: str | None,
    producer_token: str | None = None,
) -> Verdict | None:
    """A CONVERGED verdict when live ``main`` already pins the target, else None.

    The run evaluates the tree it checked out, then proposes. A proposal that
    merges in between (binding-schedule run 49703913803 planned before
    template #131 merged, then opened #132 for the same pin) leaves main
    converged while the verdict still says drifted. So: when ``origin``'s
    main is no longer the checked-out commit, the binding is evaluated again
    on live main, in a detached worktree that is removed afterwards; if it is
    converged there, nothing is proposed.

    A main that has not moved needs no second evaluation. A failure to read
    or check out live main is not an answer: it returns None and the write
    path goes on, where the push needs the same remote and fails closed.
    """
    try:
        listing = _git(
            workspace, "ls-remote", "--heads", "origin", f"refs/heads/{_BASE}"
        )
        live = next(
            (
                sha
                for sha, _, ref in (
                    line.partition("\t") for line in listing.splitlines()
                )
                if ref == f"refs/heads/{_BASE}" and sha
            ),
            None,
        )
        if live is None or live == _git(workspace, "rev-parse", "--verify", "HEAD"):
            return None
        _git(workspace, "fetch", "--quiet", "origin", live)
        scratch = pathlib.Path(tempfile.mkdtemp(prefix="l9-live-main-"))
        tree = scratch / "main"
        _git(workspace, "worktree", "add", "--quiet", "--detach", str(tree), live)
    except writer.ApplyError:
        return None
    try:
        again = evaluate(
            verdict.binding,
            tree,
            token,
            consumer=consumer,
            producer_token=producer_token,
        )
    finally:
        try:
            _git(workspace, "worktree", "remove", "--force", str(tree))
            scratch.rmdir()
        except (writer.ApplyError, OSError):
            # The scratch worktree is disposable and outside the consumer's
            # tree; a failed cleanup changes no verdict.
            pass
    if again.state != CONVERGED:
        return None
    return Verdict(
        verdict.binding,
        CONVERGED,
        f"{_BASE} moved to {live[:12]} after this run checked out and already "
        f"pins {again.target or verdict.target}; nothing proposed ({again.detail})",
        current=again.current,
        target=again.target,
        head=again.head,
        identity=again.identity,
    )


#: ``_engine_owned`` verdicts: the remote branch holds no commit beyond the
#: start (the new commit fast-forwards it), or exactly one engine proposal.
_OWNED_BEHIND = "behind"
_OWNED_STALE = "proposal"


def _engine_owned(
    workspace: pathlib.Path, branch: str, tip: str, start: str
) -> str | None:
    """Whether ``origin``'s ``branch`` at ``tip`` is provably the engine's own.

    The name alone proves nothing (anyone can push ``l9/binding/...``), so the
    commits decide. ``_OWNED_BEHIND`` when ``tip`` holds no commit ``start``
    lacks (a proposal that merged, or a branch left at main): the new commit
    fast-forwards it. ``_OWNED_STALE`` when it holds exactly one, and that
    commit is the engine's (author and committer ``IDENTITY``, subject
    ``chore(binding): ``): it may be reused or replaced. A merge beside it is not
    counted if it is what git makes of its parents ("Update branch"). One that was
    resolved by hand is somebody's work. Anything else, and any failure to read
    the branch, is None: foreign or unknown work is never touched.
    """
    if not branch.startswith("l9/binding/"):
        return None
    try:
        # The workflow checks the consumer out at depth 1. Without the history of
        # ``start``, each older commit of ``main`` would count as the branch's.
        core_ref.complete_history(workspace)
        _git(workspace, "fetch", "--quiet", "--no-tags", "origin", tip)
        listing = _git(
            workspace,
            "log",
            "--format=%T%x1f%P%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%s",
            f"{start}..{tip}",
        )
        commits = [line.split("\x1f") for line in listing.splitlines() if line]
        if not commits:
            return _OWNED_BEHIND
        own = []
        for tree, parents, *fields in commits:
            if len(parents.split()) < 2:
                own.append(fields)
            # git fails here if the parents conflict or are more than two.
            elif tree != _git(
                workspace, "merge-tree", "--write-tree", *parents.split()
            ):
                return None
    except (writer.ApplyError, core_ref.CoreRefError, ValueError):
        # ValueError: a name or subject that is not UTF-8 or holds a line separator.
        return None
    if len(own) != 1 or len(own[0]) != 5:
        return None
    author, author_email, committer, committer_email, subject = own[0]
    engine = (IDENTITY[1].partition("=")[2], IDENTITY[3].partition("=")[2])
    if (author, author_email) != engine or (committer, committer_email) != engine:
        return None
    if not subject.startswith("chore(binding): "):
        return None
    return _OWNED_STALE


def _remote_branch(workspace: pathlib.Path, branch: str) -> str | None:
    """The commit ``origin`` holds for ``branch``; None when it holds none.

    A failure to ask is not an answer either way, and it is not hidden: it
    returns None so the write path goes on to the push, which needs the same
    remote and fails closed (a ``blocked`` verdict naming ``git push``) when it
    cannot be reached. The push replaces a branch only when ``_engine_owned``
    proved it the engine's, and then under a lease on the tip read here.
    """
    try:
        listing = _git(
            workspace, "ls-remote", "--heads", "origin", f"refs/heads/{branch}"
        )
    except writer.ApplyError:
        return None
    for line in listing.splitlines():
        sha, _, ref = line.partition("\t")
        if ref == f"refs/heads/{branch}" and sha:
            return sha
    return None


def _pr(
    repository: str, token: str, branch: str, base: str, title: str, body: str
) -> dict:
    existing = _open_pull(repository, token, branch)
    if existing is not None:
        return existing
    _, created = _request(
        "POST",
        f"{API}/repos/{repository}/pulls",
        token,
        {"title": title, "head": branch, "base": base, "body": body},
    )
    return created


#: Workflow-run conclusions that count as green for a required proof.
_GREEN = frozenset({"success"})


@dataclass(frozen=True)
class Readiness:
    """Whether the engine may merge its open proposal now, and why (not)."""

    ready: bool
    reason: str
    head: str | None = None
    behind: bool = False
    #: The refusal cannot change while the head stays where it is (``_Final``).
    final: bool = False


def _rule_contexts(rule: object) -> list[str]:
    """The contexts one ``required_status_checks`` rule names (else none)."""
    if not isinstance(rule, dict) or rule.get("type") != "required_status_checks":
        return []
    checks = (rule.get("parameters") or {}).get("required_status_checks") or []
    contexts = [c.get("context") for c in checks if isinstance(c, dict)]
    return [c for c in contexts if isinstance(c, str) and c]


def _required_contexts(repository: str, token: str, base: str) -> list[str]:
    """The status-check contexts the base branch's rules require."""
    _, rules = _request("GET", f"{API}/repos/{repository}/rules/branches/{base}", token)
    listed: list[Any] = rules if isinstance(rules, list) else []
    contexts: list[str] = []
    for rule in listed:
        contexts += [c for c in _rule_contexts(rule) if c not in contexts]
    return contexts


#: GitHub's merge verdict for a pull request whose base requires checks: it is
#: mergeable and every commit status on its head passes (GraphQL
#: ``MergeStateStatus.CLEAN``). Every other value refuses: ``blocked`` (a
#: required check failing or pending, or another base rule unmet), ``behind``,
#: ``unstable`` (a non-required status not passing), ``dirty``, ``draft``,
#: ``has_hooks``, ``unknown`` (not computed yet) or absent.
_CLEAN = "clean"

#: The states GitHub gives a failing check and a pending one alike.
_RED_OR_PENDING = frozenset({"blocked", "unstable"})

#: Why a ``mergeable_state`` other than clean refuses, for the run's log.
_UNCLEAN = {
    "blocked": "a required check is failing or pending, or another base rule is unmet",
    "behind": "it is behind its base",
    "unstable": "a status on its head is not passing",
    "dirty": "it conflicts with its base",
    "draft": "it is a draft",
    "unknown": "GitHub has not computed its mergeability yet",
}


#: The one ``mergeable_state`` that says the pull request conflicts with its base.
_DIRTY = "dirty"


class _Final(str):
    """A refusal no wait can change while the proposal's head stays where it is.

    Three things are final: every workflow run on the live head has completed and
    at least one is not green, the pull request conflicts with its base, or no run
    ever came where the base requires no check (``_Unproven``). A bounded settle wait stops asking about such a proposal at once
    (``_await_settle``); the gate's answer and the merge are unchanged. Anything
    still running, not started, ambiguous or unreadable is an ordinary ``str``,
    and is waited on.
    """

    __slots__ = ()


class _Unproven(_Final):
    """The final refusal of a head that no workflow ever ran on, where the base
    requires no check: its proposal is reported ``unproven`` (``_runs_refusal``).
    """

    __slots__ = ()


def _instant(text: object) -> float | None:
    """A GitHub timestamp as seconds since the epoch; None when it is not one."""
    try:
        return datetime.datetime.fromisoformat(str(text)).timestamp()
    except ValueError:
        return None


def _head_age(repository: str, token: str, head: str, opened: object) -> float | None:
    """For how long workflows could have started on ``head``; None if unknown.

    Counted from the later of the pull request's opening and the head's commit:
    a branch the engine reuses is older than its pull request, and an
    ``update-branch`` commit is younger. The commit is read only when the pull
    request alone is old enough to matter.
    """
    began = _instant(opened)
    if began is None or _now() - began < NO_RUN_HEAD_AGE:
        return None if began is None else _now() - began
    try:
        _, commit = _request("GET", f"{API}/repos/{repository}/commits/{head}", token)
    except writer.ApplyError:
        return None
    committer = (commit.get("commit") or {}).get("committer") or {}
    committed = _instant(committer.get("date"))
    return None if committed is None else _now() - max(began, committed)


def _red_and_complete(repository: str, token: str, head: str) -> bool:
    """Whether the workflow runs on ``head`` are all complete and one is not green.

    Read from the Actions runs (``actions:read``; MC-A557 denies check runs),
    newest per workflow file. No run at all, a queued or running one, and an
    unreadable answer are all False: the proposal's checks may not have started
    yet, so it is waited on.
    """
    try:
        _, listing = _request(
            "GET",
            f"{API}/repos/{repository}/actions/runs?head_sha={head}&per_page=100",
            token,
        )
    except writer.ApplyError:
        return False
    runs = listing.get("workflow_runs") if isinstance(listing, dict) else None
    if not isinstance(runs, list):
        return False
    newest = _newest_runs(runs)
    if not newest or any(r.get("status") != "completed" for r in newest.values()):
        return False
    return any(r.get("conclusion") not in _GREEN | _NEUTRAL for r in newest.values())


def _proof_green(repository: str, token: str, sha: str, proof: str) -> bool:
    """Whether the proof workflow ``proof`` ran green on ``sha``."""
    if not proof.startswith(".github/workflows/"):
        return False
    _, listing = _request(
        "GET",
        f"{API}/repos/{repository}/actions/runs?head_sha={sha}&per_page=100",
        token,
    )
    runs = listing.get("workflow_runs", []) if isinstance(listing, dict) else []
    mine = [run for run in runs if run.get("path") == proof]
    if not mine:
        return False
    newest = max(mine, key=lambda run: str(run.get("created_at") or ""))
    return newest.get("status") == "completed" and newest.get("conclusion") in _GREEN


def _merge_ready(
    repository: str, token: str, number: int, members: Sequence[Binding]
) -> Readiness:
    """The mechanical gate that replaces review of a binding bump (MC-A545).

    Founder ruling 2026-12-16, verbatim: "Repo specific: false / Org wide: true
    / Reduce friction: true / Close autonomous dependency updating loop: true".
    The engine merges its own proposal only when ALL hold:

    * the repository is not held (.github merges are the Founder's: the
      proposal stops at green and waits);
    * every member binding auto-merges: none opted out, and a contract says so
      explicitly (``auto_merge: true``);
    * the pull request is open, not a draft, and current with its base;
    * the base branch requires at least one status check (its rules), and
      GitHub reports the pull request ``clean`` on the LIVE head this call
      reads (MC-A557: its merge verdict, since the App cannot read check
      runs); any other state, and any unreadable answer, refuses. Where the
      base requires none (FO-11 retired the organization's required check),
      every GitHub Actions run on that head must prove it green instead
      (``_runs_refusal``); no run is never proof;
    * every member that requires a proof has its proof workflow green there.
    """
    refusal = _policy_refusal(repository, members)
    if refusal is not None:
        return Readiness(False, refusal)
    _, pull = _request("GET", f"{API}/repos/{repository}/pulls/{number}", token)
    if pull.get("state") != "open" or pull.get("draft"):
        return Readiness(False, f"#{number} is not an open, ready pull request")
    head = (pull.get("head") or {}).get("sha")
    base = (pull.get("base") or {}).get("ref")
    if not isinstance(head, str) or not isinstance(base, str):
        return Readiness(False, f"#{number} names no head or base")
    _, compare = _request(
        "GET", f"{API}/repos/{repository}/compare/{base}...{head}", token
    )
    behind = compare.get("behind_by")
    if not isinstance(behind, int):
        return Readiness(False, f"#{number}'s position against {base} is unknown", head)
    if behind > 0:
        return Readiness(
            False, f"#{number} is behind {base}; it merges once current", head, True
        )
    state = pull.get("mergeable_state")
    refusal = _checks_refusal(
        repository, token, base, head, number, state, pull.get("created_at")
    )
    if refusal is None:
        refusal = _proof_refusal(repository, token, head, members)
        if refusal is not None and _red_and_complete(repository, token, head):
            refusal = _Final(refusal)
    if refusal is not None:
        final = isinstance(refusal, _Final) or state == _DIRTY
        return Readiness(False, refusal, head, final=final)
    return Readiness(
        True,
        f"GitHub reports {head[:12]} clean, and {base}'s required checks or, "
        "where it requires none, every workflow run on the head prove it green",
        head,
    )


def _policy_refusal(repository: str, members: Sequence[Binding]) -> str | None:
    """Why the engine may not merge here at all, before any read; else None."""
    if repository.lower() in model.HELD_REPOSITORIES:
        return (
            f"{repository} is held: its merges are reserved to the Founder, so "
            "the proposal stops at green and waits"
        )
    for binding in members:
        if not binding.policy.auto_merge:
            return f"{binding.id} does not auto-merge"
    return None


def _checks_refusal(
    repository: str,
    token: str,
    base: str,
    head: str,
    number: int,
    state: object,
    opened: object,
) -> str | None:
    """Why the required checks do not prove ``head`` green; else None.

    MC-A557: the engine's App cannot read check runs (``checks`` is not
    granted; run 49890715009 got HTTP 403), so GitHub's own verdict decides:
    the pull request's ``mergeable_state``, read in the same response that
    bound ``head``. ``clean`` alone cannot tell a base that requires checks
    from one that requires none, so the base's rules (readable) must name at
    least one required check first.
    """
    required = _required_contexts(repository, token, base)
    if not required:
        return _runs_refusal(repository, token, base, head, number, state, opened)
    if state != _CLEAN:
        why = _UNCLEAN.get(str(state), "its merge state is not clean")
        reason = (
            f"#{number} at {head[:12]} is {state or 'of unknown merge state'}, "
            f"not clean: {why} (required: {', '.join(required)})"
        )
        # ``blocked`` and ``unstable`` do not say failing from pending; the
        # workflow runs on the head do. A red run there keeps the state unclean
        # for as long as the head stays.
        if state in _RED_OR_PENDING and _red_and_complete(repository, token, head):
            return _Final(reason)
        return reason
    return None


#: A workflow run that neither proves nor disproves its head: every job was
#: skipped by its own condition. It never counts as the run that proves green.
_NEUTRAL = frozenset({"skipped"})


def _newest_runs(runs: Sequence[object]) -> dict[str, dict[str, Any]]:
    """The newest workflow run of each workflow file, by its creation time;
    a run that names no workflow file is not one."""
    newest: dict[str, dict[str, Any]] = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        path = run.get("path")
        if not isinstance(path, str) or not path:
            continue
        created = str(run.get("created_at") or "")
        if path not in newest or created > str(newest[path].get("created_at") or ""):
            newest[path] = run
    return newest


def _runs_refusal(
    repository: str,
    token: str,
    base: str,
    head: str,
    number: int,
    state: object,
    opened: object,
) -> str | None:
    """Why the repository's own CI does not prove ``head`` green when ``base``
    names no required check; else None (CC-11, founder decision FO-11: the
    organization's required check is retired, and binding proposals still
    merge only on proof).

    No required check is never itself proof. The evidence is every GitHub
    Actions run on exactly ``head``, newest per workflow file (``actions:read``,
    which the App holds; MC-A557 denies check runs): at least one ran and
    succeeded, none is still running, and every other one succeeded or was
    skipped by its own condition. GitHub must also report the pull request
    ``clean`` (no conflict, no failing status). A run that fails, is pending,
    is cancelled, or no run at all, refuses.

    Runs take a moment to appear, so a head without any is waited on until it is
    ``NO_RUN_HEAD_AGE`` old. After that none is coming, and the refusal is
    ``_Unproven``. A proposal that conflicts, or whose mergeability is not known
    yet, is never called that: GitHub starts no pull request workflow on a
    conflict, so there the conflict is the reason.
    """
    _, listing = _request(
        "GET",
        f"{API}/repos/{repository}/actions/runs?head_sha={head}&per_page=100",
        token,
    )
    runs = listing.get("workflow_runs") if isinstance(listing, dict) else None
    if not isinstance(runs, list):
        return f"#{number}'s workflow runs at {head[:12]} are unreadable"
    newest = _newest_runs(runs)
    if not runs and state not in (_DIRTY, "unknown", None):
        age = _head_age(repository, token, head, opened)
        if age is not None and age >= NO_RUN_HEAD_AGE:
            return _Unproven(
                "unproven: no workflow runs on this head and the default branch "
                f"requires no check (#{number} at {head[:12]}, {age / 3600:.1f} h "
                f"old). Not merged and not waited on: {repository} has to require "
                f"a check on {base}, or run a workflow on the proposal"
            )
    if not newest:
        return (
            f"{base} requires no status check and no workflow ran on "
            f"{head[:12]}, so nothing proves #{number} green"
        )
    pending = sorted(p for p, r in newest.items() if r.get("status") != "completed")
    if pending:
        return f"#{number} at {head[:12]} has workflows still running: {', '.join(pending)}"
    failing = sorted(
        p for p, r in newest.items() if r.get("conclusion") not in _GREEN | _NEUTRAL
    )
    if failing:
        return _Final(
            f"#{number} at {head[:12]} has workflows not green: {', '.join(failing)}"
        )
    if not any(r.get("conclusion") in _GREEN for r in newest.values()):
        return (
            f"{base} requires no status check and every workflow on {head[:12]} "
            f"was skipped, so nothing proves #{number} green"
        )
    if state != _CLEAN:
        why = _UNCLEAN.get(str(state), "its merge state is not clean")
        return (
            f"#{number} at {head[:12]} is {state or 'of unknown merge state'}, "
            f"not clean: {why}"
        )
    return None


def _proof_refusal(
    repository: str, token: str, head: str, members: Sequence[Binding]
) -> str | None:
    """Why a member's required proof is not green on ``head``; else None."""
    for binding in members:
        if binding.policy.requires_proof and not _proof_green(
            repository, token, head, str(binding.proof or "")
        ):
            return f"{binding.id}'s proof {binding.proof} is not green"
    return None


def _merge(repository: str, token: str, number: int, head: str) -> None:
    """Merge ``number`` at exactly ``head``; GitHub refuses if the head moved."""
    _request(
        "PUT",
        f"{API}/repos/{repository}/pulls/{number}/merge",
        token,
        {"sha": head, "merge_method": "squash"},
    )


def _update_branch(repository: str, token: str, number: int, head: str) -> None:
    """Bring a behind proposal current with its base (a merge, never a rebase)."""
    _request(
        "PUT",
        f"{API}/repos/{repository}/pulls/{number}/update-branch",
        token,
        {"expected_head_sha": head},
    )


def _merge_conflict(error: writer.ApplyError) -> bool:
    """Whether ``update-branch`` was refused because base and head conflict."""
    text = str(error)
    return "failed with HTTP 422" in text and "merge conflict" in text.lower()


def _settle(
    repository: str, token: str, number: int, members: Sequence[Binding]
) -> tuple[bool, str]:
    """Merge an open proposal that passes the gate; otherwise say why it waits.

    The reason is a ``_Final`` when no wait can change it on this head.
    """
    try:
        readiness = _merge_ready(repository, token, number, members)
        if readiness.ready:
            assert readiness.head is not None
            _merge(repository, token, number, readiness.head)
            return (
                True,
                f"merged #{number} at {readiness.head[:12]} ({readiness.reason})",
            )
        if readiness.behind and readiness.head is not None:
            try:
                _update_branch(repository, token, number, readiness.head)
            except writer.ApplyError as error:
                refused = f"#{number} not merged: {error}"
                # GitHub could not merge the base in: the proposal conflicts.
                return False, _Final(refused) if _merge_conflict(error) else refused
            return False, f"updated #{number} with its base; {readiness.reason}"
        if isinstance(readiness.reason, _Final):
            return False, readiness.reason
        if readiness.final:
            return False, _Final(readiness.reason)
        return False, readiness.reason
    except writer.ApplyError as error:
        return False, f"#{number} not merged: {error}"


def _waiting_state(why: str) -> str:
    """The state of a proposal ``_settle`` did not merge, from its reason."""
    return UNPROVEN if isinstance(why, _Unproven) else PROPOSED


#: The prefix of every branch ``converge`` proposes on (see its ``branch``).
_BRANCH_PREFIX = "l9/binding/"
#: The branch segment a grouped core-ref proposal uses in place of an id.
_GROUP_SEGMENT = "core-ref"


@dataclass(frozen=True)
class Settlement:
    """What ``settle`` did with one pull request, and why."""

    state: str
    detail: str
    members: tuple[str, ...] = ()
    #: A ``proposed`` that waiting cannot change on this head (``_Final``).
    final: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "detail": self.detail,
            "members": list(self.members),
        }


#: ``settle`` states: the pull request is not one the engine proposed.
IGNORED = "ignored"


def _pull_files(repository: str, token: str, number: int) -> list[str]:
    """Every path ``number`` changes, page by page."""
    files: list[str] = []
    page = 1
    while True:
        _, listing = _request(
            "GET",
            f"{API}/repos/{repository}/pulls/{number}/files?per_page=100&page={page}",
            token,
        )
        batch: list[Any] = listing if isinstance(listing, list) else []
        files += [
            str(entry.get("filename"))
            for entry in batch
            if isinstance(entry, dict) and entry.get("filename")
        ]
        if len(batch) < 100:
            return files
        page += 1


def _shape_refusal(consumer: str, pull: dict) -> str | None:
    """Why ``pull`` is not shaped like a ``converge`` proposal; else None."""
    head = pull.get("head") or {}
    ref = head.get("ref")
    if not isinstance(ref, str) or not ref.startswith(_BRANCH_PREFIX):
        return f"head {ref!r} is not a binding proposal branch"
    source = (head.get("repo") or {}).get("full_name")
    if not isinstance(source, str) or source.lower() != consumer.lower():
        return f"head is in {source!r}, not {consumer}"
    if (pull.get("base") or {}).get("ref") != _BASE:
        return f"it does not target {_BASE}"
    if (pull.get("user") or {}).get("type") != "Bot":
        return "it was not opened by the engine's App"
    segment, _, version = ref[len(_BRANCH_PREFIX) :].partition("/")
    if not segment or not version:
        return f"head {ref!r} names no binding and version"
    return None


def _proposal_members(
    bindings: Bindings, pull: dict, files: Sequence[str]
) -> tuple[list[Binding], str | None]:
    """The bindings a pull request proposes, from its shape; else why it is not one.

    Only the shape ``converge`` gives a proposal is accepted: a head branch in
    the consumer itself (never a fork) named ``l9/binding/<id>/<version>`` or
    ``l9/binding/core-ref/<version>``, targeting ``main``, opened by a bot. The
    member set is read from the consumer's own declaration on its default
    branch, so a pull request can never opt itself into merging.
    """
    refusal = _shape_refusal(bindings.consumer, pull)
    if refusal is not None:
        return [], refusal
    ref = str((pull.get("head") or {}).get("ref"))
    segment = ref[len(_BRANCH_PREFIX) :].partition("/")[0]
    by_id = {binding.id: binding for binding in bindings.bindings}
    if segment in by_id and by_id[segment].klass != model.CORE_REF:
        return [by_id[segment]], None
    if segment in by_id or segment == _GROUP_SEGMENT:
        # A core-ref proposal (lone or grouped) moves exactly its members'
        # files (``_only_changed``), so the files it changes name its members.
        changed = set(files)
        members = [
            binding
            for binding in bindings.bindings
            if binding.klass == model.CORE_REF and str(binding.file) in changed
        ]
        if members:
            return members, None
        return [], "it changes no declared core-ref file"
    return [], f"{bindings.consumer} declares no binding {segment!r}"


def settle(bindings: Bindings, token: str, number: int) -> Settlement:
    """Merge one open binding proposal that passes the gate, and nothing else.

    The settle-only path (CI-CONVERGENCE N): no planning, no proposals, no
    writes but the gate's own merge (or update-branch) of ``number``. It
    exists so a proposal can merge when its CI completes instead of at the
    next scheduled converge run, and it runs exactly the gate that run runs
    (``_settle``): live head green, current with its base, required proofs
    green, opt-outs and contracts refused, held repositories never merged.
    The core-ref equal-pin proof was established when the proposal was built
    and is re-proved by the consumer's own required checks on the head.
    """
    repository = bindings.consumer
    try:
        _, pull = _request("GET", f"{API}/repos/{repository}/pulls/{number}", token)
        if not isinstance(pull, dict) or pull.get("state") != "open":
            return Settlement(IGNORED, f"#{number} is not an open pull request")
        members, why = _proposal_members(
            bindings, pull, _pull_files(repository, token, number)
        )
    except writer.ApplyError as error:
        return Settlement(BLOCKED, f"#{number} could not be read: {error}")
    if why is not None:
        return Settlement(IGNORED, f"#{number} is not a binding proposal: {why}")
    names = tuple(member.id for member in members)
    merged, detail = _settle(repository, token, number, members)
    return Settlement(
        MERGED if merged else _waiting_state(detail),
        detail,
        names,
        final=not merged and isinstance(detail, _Final),
    )


def _optional(url: str, token: str) -> tuple[int, dict | list]:
    """GET that treats 404 as an answer rather than a failure."""
    request = urllib.request.Request(url, method="GET")
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
            return response.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return 404, {}
        raise writer.ApplyError(f"GET {url} failed with HTTP {error.code}") from error
    except urllib.error.URLError as error:
        raise writer.ApplyError(f"GET {url} failed: {error.reason}") from error
    except remote.LOST as error:
        raise writer.ApplyError(f"GET {url} failed: {error!r}") from error
    except ValueError as error:
        raise writer.ApplyError(f"GET {url} sent no JSON: {error}") from error


def _org_page(org: str, token: str, page: int) -> tuple[list[str], int]:
    """One page of the organization's repositories, and the page's length.

    A page that is not a list of repositories (a 404, or a body of any other
    shape) raises: discovery that read less than the whole organization is
    incomplete, and it never reports a shorter list as the answer.
    """
    url = f"{API}/orgs/{org}/repos?per_page=100&page={page}"
    status, batch = _optional(url, token)
    if status != 200 or not isinstance(batch, list):
        raise writer.ApplyError(
            f"GET {url} answered {status} without a repository list; "
            "discovery is incomplete, so no consumer list is reported"
        )
    names = [
        entry["full_name"]
        for entry in batch
        if isinstance(entry, dict)
        and isinstance(entry.get("full_name"), str)
        # GitHub refuses every write to an archived repository, so a leg for
        # one could only fail; the census reports its pins as obsolete.
        and entry.get("archived") is not True
    ]
    return names, len(batch)


def _lock_names(repository: str, lock: str, token: str) -> str | None:
    """The text of ``repository``'s lock at the default branch, if readable."""
    status, body = _optional(f"{API}/repos/{repository}/contents/{lock}", token)
    if status != 200 or not isinstance(body, dict):
        return None
    content = body.get("content")
    if body.get("encoding") != "base64" or not isinstance(content, str) or not content:
        # Over the contents API size limit: the converge job reads the real
        # lock and derives nothing if the package is not there.
        return ""
    try:
        return base64.b64decode(content).decode("utf-8")
    except ValueError:  # binascii.Error and UnicodeDecodeError are both ValueError
        return ""


def _uses_a_default_library(
    repository: str, policy: defaults.DefaultsPolicy, token: str
) -> bool:
    for library in policy.libraries:
        if library.producer == repository:
            continue
        text = _lock_names(repository, library.lock, token)
        if text is None:
            continue
        if text == "" or re.search(
            rf'(?m)^name = "{re.escape(library.package)}"$', text
        ):
            return True
    # A contract default applies where the consumer carries its pin file.
    for contract in policy.contracts:
        if contract["producer"] == repository:
            continue
        status, _ = _optional(
            f"{API}/repos/{repository}/contents/{contract['file']}", token
        )
        if status == 200:
            return True
    return False


def _has_standard_release(
    repository: str,
    rules: tuple[standard_release.StandardRelease, ...],
    exceptions: tuple[defaults.Exception_, ...],
    token: str,
) -> bool:
    """Whether ``repository`` carries a workflow a standing rule admits, unlisted."""
    for rule in rules:
        if not rule.covers(repository, rule.workflow, exceptions):
            continue
        text = _lock_names(repository, rule.workflow, token)
        # "": present but not served inline. The converge job reads the real file
        # and derives nothing when it does not fit.
        if text is not None and (text == "" or rule.fits(text)):
            return True
    return False


def discover(org: str, token: str) -> list[str]:
    """Every repository in the organization with a binding, declared or derived.

    A repository is in scope when it declares ``.l9/bindings.yaml``, when Core's
    release plane names it (core-ref defaults), when it carries the standard
    release workflow (``standard_release.py``), when its lock resolves a package
    an organization default follows, or when a vendored edge names it
    (``.l9/binding-defaults.yaml``).
    The converge job then derives exactly what applies; a repository with
    nothing to converge reports "none declared or derived" and writes nothing.

    The listing is the run's whole scope: a consumer it misses is never
    evaluated, and an empty list skips every converge job, so a run that read
    nothing would look exactly like a run that found everything converged.
    Each organization page must be a repository list (``_org_page`` raises
    otherwise); only an empty page or a short page ends the walk. An unreadable
    policy or release plane fails the discovery rather than narrowing it.
    """
    try:
        policy = defaults.load_policy()
        planned = set(defaults.release_plane_repositories())
        # A vendored edge names its consumer, so there is nothing to look for.
        planned |= {consumer for consumer, _ in policy.vendored}
        exceptions = defaults.exceptions()
        rules = standard_release.load_all()
    except (model.BindingsInvalid, core_ref.CoreRefError) as error:
        raise writer.ApplyError(f"organization defaults unreadable: {error}") from error
    repositories: list[str] = []
    page = 1
    while True:
        names, length = _org_page(org, token, page)
        repositories.extend(names)
        if length < 100:
            break
        page += 1
    found: list[str] = []
    for repository in repositories:
        status, _ = _optional(
            f"{API}/repos/{repository}/contents/{model.PATH.as_posix()}", token
        )
        if (
            status == 200
            or repository in planned
            or _has_standard_release(repository, rules, exceptions, token)
            or _uses_a_default_library(repository, policy, token)
        ):
            found.append(repository)
    return found


#: How often a bounded settle wait asks again (seconds).
SETTLE_POLL_SECONDS = 30.0
#: The longest settle wait accepted: inside the one-hour life of the App
#: installation token the run minted before converging.
MAX_SETTLE_WAIT = 2700.0
#: How old (seconds) a head without one workflow run must be before the engine
#: stops expecting any: the longest wait a run may give a proposal. A head that
#: old has had it in full, so only its first run waits.
NO_RUN_HEAD_AGE = MAX_SETTLE_WAIT


def _settle_wait(text: str) -> float | None:
    """``--settle-wait`` as seconds within 0..MAX_SETTLE_WAIT; else None."""
    try:
        seconds = float(text)
    except ValueError:
        return None
    if not 0 <= seconds <= MAX_SETTLE_WAIT:
        return None
    return seconds


#: The clock and sleep a settle wait uses (module-level so tests drive them).
_clock = time.monotonic
_sleep = time.sleep
#: The wall clock a head's age is measured on (``_head_age``).
_now = time.time


def _await_settle(
    verdicts: list[Verdict],
    waiting: list[tuple[list[int], int]],
    bindings: Bindings,
    token: str,
    wait: float,
) -> None:
    """Settle this run's armed proposals once their CI completes (MC-A558).

    A merge must not wait for the next scheduled run (CI-CONVERGENCE N), and no
    CI-completion event reaches this identity without a new credential, so the
    run that opened (or found) a proposal waits for it, bounded by ``wait``
    seconds, asking the settle entry point (``settle``, the MC-A545/A557 gate)
    every ``SETTLE_POLL_SECONDS``. A proposal that merges is ``merged``; one
    the gate still refuses at the deadline (pending, behind, unreadable)
    stays ``proposed`` for the next run, with the gate's last reason logged.

    A refusal that cannot change on the proposal's head is not waited on
    (2026-12-29): every workflow run there completed and one is not green, or
    the proposal conflicts with its base (``_Final``). It gets the deadline's
    verdict at once, with the seconds actually waited. Over 2026-12-22..29
    such proposals held 51 of 803 scheduled converge jobs for the whole 2700 s.
    A head that no workflow ran on, where no check is required, is the third
    such refusal once it is ``NO_RUN_HEAD_AGE`` old; it ends ``unproven``.
    """
    began = _clock()
    deadline = began + wait
    pending = list(waiting)
    last: dict[int, str] = {}
    while pending:
        still: list[tuple[list[int], int]] = []
        for positions, number in pending:
            outcome = settle(bindings, token, number)
            if outcome.state == MERGED:
                _mirror(verdicts, positions, MERGED, outcome.detail)
            elif outcome.state == IGNORED:
                _mirror(verdicts, positions, PROPOSED, outcome.detail)
            elif outcome.state == UNPROVEN:
                _mirror(verdicts, positions, UNPROVEN, outcome.detail)
            elif outcome.final:
                _mirror(
                    verdicts,
                    positions,
                    PROPOSED,
                    f"#{number} not merged after waiting {_clock() - began:g}s "
                    f"for its CI: {outcome.detail}; left for the next run",
                )
            else:
                last[number] = outcome.detail
                still.append((positions, number))
        pending = still
        remaining = deadline - _clock()
        if not pending or remaining <= 0:
            break
        _sleep(min(SETTLE_POLL_SECONDS, remaining))
    for positions, number in pending:
        _mirror(
            verdicts,
            positions,
            PROPOSED,
            f"#{number} not merged after waiting {wait:g}s for its CI: "
            f"{last.get(number, 'no verdict')}; left for the next run",
        )


def _live_head(workspace: pathlib.Path) -> str | None:
    """The commit ``origin``'s default branch names now; None when unreadable."""
    try:
        listing = _git(
            workspace, "ls-remote", "--heads", "origin", f"refs/heads/{_BASE}"
        )
    except writer.ApplyError:
        return None
    for line in listing.splitlines():
        sha, _, ref = line.partition("\t")
        if ref == f"refs/heads/{_BASE}" and sha:
            return sha
    return None


def _blob(workspace: pathlib.Path, revision: str, path: str) -> bytes:
    """The exact bytes ``path`` holds at ``revision`` (binary-safe)."""
    result = subprocess.run(
        ["git", "show", f"{revision}:{path}"],
        cwd=workspace,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise writer.ApplyError(
            f"git show {revision}:{path} failed: "
            f"{result.stderr.decode('utf-8', 'replace').strip()[:400]}"
        )
    return result.stdout


def _tree_entry(workspace: pathlib.Path, revision: str, path: str) -> tuple[str, str]:
    """``(mode, object)`` of ``path`` at ``revision``; refuses anything not a file."""
    listing = _git(workspace, "ls-tree", revision, "--", path)
    meta, _, name = listing.partition("\t")
    parts = meta.split()
    if name != path or len(parts) != 3 or parts[1] != "blob":
        raise writer.ApplyError(
            f"{path} at {revision[:12]} is not a single file ({listing!r}); a "
            "direct delivery writes files only"
        )
    return parts[0], parts[2]


def _api_commit(
    repository: str,
    token: str,
    workspace: pathlib.Path,
    base: str,
    message: str,
) -> str:
    """Create on GitHub, by the Git Data API, the commit local ``HEAD`` holds.

    ``HEAD`` is the engine's one local commit on ``base``. Each changed file is
    uploaded as a blob, a tree is built on ``base``'s tree, and a commit with
    the single parent ``base`` is created. Each object GitHub returns must be
    the object git computed locally (the same blob, the same tree), so what
    lands is byte-exact what the rewrite wrote; anything else refuses.
    """
    status = _git(workspace, "diff", "--no-renames", "--name-status", base, "HEAD")
    entries: list[dict[str, object]] = []
    for line in status.splitlines():
        change, _, path = line.partition("\t")
        if not path or path.startswith('"'):
            raise writer.ApplyError(
                f"cannot deliver {line!r} directly: an unusual path is never guessed"
            )
        if change == "D":
            mode, _ = _tree_entry(workspace, base, path)
            entries.append({"path": path, "mode": mode, "type": "blob", "sha": None})
            continue
        if change not in {"A", "M", "T"}:
            raise writer.ApplyError(f"cannot deliver change {change!r} on {path}")
        mode, local = _tree_entry(workspace, "HEAD", path)
        content = base64.b64encode(_blob(workspace, "HEAD", path)).decode("ascii")
        _, blob = _request(
            "POST",
            f"{API}/repos/{repository}/git/blobs",
            token,
            {"content": content, "encoding": "base64"},
        )
        if blob.get("sha") != local:
            raise writer.ApplyError(
                f"GitHub stored {path} as {blob.get('sha')}, not the local "
                f"blob {local}; nothing delivered"
            )
        entries.append({"path": path, "mode": mode, "type": "blob", "sha": local})
    if not entries:
        raise writer.ApplyError("the local commit changes nothing; nothing delivered")
    base_tree = _git(workspace, "rev-parse", f"{base}^{{tree}}")
    want_tree = _git(workspace, "rev-parse", "HEAD^{tree}")
    _, tree = _request(
        "POST",
        f"{API}/repos/{repository}/git/trees",
        token,
        {"base_tree": base_tree, "tree": entries},
    )
    if tree.get("sha") != want_tree:
        raise writer.ApplyError(
            f"GitHub built tree {tree.get('sha')}, not the local tree "
            f"{want_tree}; nothing delivered"
        )
    _, commit = _request(
        "POST",
        f"{API}/repos/{repository}/git/commits",
        token,
        {"message": message, "tree": want_tree, "parents": [base]},
    )
    sha = commit.get("sha")
    if not isinstance(sha, str) or not sha:
        raise writer.ApplyError(f"GitHub returned no commit for {repository}")
    return sha


def _advance(repository: str, token: str, sha: str) -> str | None:
    """Move the default branch to ``sha``, never forced; None when it moved.

    ``force: false`` makes GitHub refuse anything that is not a fast-forward,
    so the branch moves only if it still names ``sha``'s parent. A refusal
    (HTTP 409 or 422) is returned as its message for the caller to judge; any
    other failure raises.
    """
    try:
        _request(
            "PATCH",
            f"{API}/repos/{repository}/git/refs/heads/{_BASE}",
            token,
            {"sha": sha, "force": False},
        )
    except writer.ApplyError as error:
        text = str(error)
        if "HTTP 409" in text or "HTTP 422" in text:
            return text
        raise
    return None


class _DirectRefused(Exception):
    """The default branch refused a direct commit and did not move.

    A branch-protection rule with no bypass for the engine answers every direct
    delivery this way (F-686-1). It is not an error of the change, so the
    caller delivers the same change as a proposal instead.
    """


def _deliver_direct(
    workspace: pathlib.Path,
    verdicts: list[Verdict],
    position: int,
    riders: list[int],
    bindings: Bindings,
    token: str,
    producer_token: str | None,
    base: str,
    branch: str,
) -> str:
    """Deliver one binding (or group) as one commit on the default branch.

    The plan is the one ``evaluate`` reached and ``_write_change`` writes; only
    the delivery differs from a proposal: no branch is pushed and no pull
    request is opened. When the default branch moved under the write, it is
    read again, every member is evaluated again on it (a binding already
    converged there stops), and the change is rewritten on it, at most
    ``DIRECT_ATTEMPTS`` times. It is never forced. Returns the commit the
    default branch names afterwards, for the next binding to start from.

    Raises ``_DirectRefused`` when GitHub refuses the commit and the branch did
    not move: nothing was written, and the verdicts are left as they were.
    """
    positions = [position, *riders]
    for attempt in range(1, DIRECT_ATTEMPTS + 1):
        written = _write_change(
            workspace, verdicts, position, riders, bindings, base, branch
        )
        if written is None:
            _mirror(
                verdicts,
                positions,
                BLOCKED,
                "the refresh produced no change, so the lock still drifts",
            )
            return base
        label, detail, _, _, _ = written
        verdict = verdicts[position]
        assert verdict.identity is not None
        _confine_direct(workspace, verdict.binding)
        subject = f"chore(binding): {label} -> {verdict.identity.version} {SKIP_CI}"
        _git(workspace, "add", "--all")
        _git(workspace, *IDENTITY, "commit", "-m", subject, "-m", detail)
        sha = _api_commit(
            bindings.consumer, token, workspace, base, f"{subject}\n\n{detail}"
        )
        refused = _advance(bindings.consumer, token, sha)
        if refused is None:
            _git(workspace, "fetch", "--quiet", "--no-tags", "origin", _BASE)
            _mirror(
                verdicts,
                positions,
                DELIVERED,
                f"committed {sha[:12]} to {_BASE} for {verdict.identity.version} "
                f"(direct delivery, no pull request, {SKIP_CI}): {detail}",
            )
            return sha
        live = _live_head(workspace)
        if live is None or live == base:
            # The branch did not move: GitHub refused the commit itself (a
            # ruleset without the engine's bypass, for one). Nothing landed.
            raise _DirectRefused(
                f"{_BASE} refused the direct commit {sha[:12]} without moving: "
                f"{refused}"
            )
        # Re-read, re-plan: evaluate every member again on the live branch.
        _git(workspace, "fetch", "--quiet", "--no-tags", "origin", live)
        _git(workspace, "switch", "--discard-changes", "-C", branch, live)
        _git(workspace, "clean", "-d", "--force", "--quiet")
        for member in positions:
            verdicts[member] = evaluate(
                verdicts[member].binding,
                workspace,
                token,
                consumer=bindings.consumer,
                producer_token=producer_token,
            )
        base = live
        lead = verdicts[position]
        if lead.state != DRIFTED:
            # Converged on the moved branch (or blocked there): its own
            # verdict is the answer, and nothing is written.
            return base
        if any(verdicts[rider].state != DRIFTED for rider in riders):
            _mirror(
                verdicts,
                positions,
                BLOCKED,
                f"{_BASE} moved to {live[:12]} and the core-ref group no longer "
                "drifts together; the next run delivers it",
            )
            return base
        if attempt == DIRECT_ATTEMPTS:
            break
    _mirror(
        verdicts,
        positions,
        BLOCKED,
        f"{_BASE} moved under each of {DIRECT_ATTEMPTS} direct deliveries; "
        "nothing written, never forced; the next run delivers it",
    )
    return base


def _write_change(
    workspace: pathlib.Path,
    verdicts: list[Verdict],
    position: int,
    riders: list[int],
    bindings: Bindings,
    base: str,
    branch: str,
    producer_token: str | None = None,
) -> tuple[str, str, dict[str, str], dict[str, str], list[str]] | None:
    """Write one binding's (or one core-ref group's) change on ``base``.

    The workspace is switched to ``branch`` at ``base`` in a tree holding
    nothing but what ``base`` holds, then the binding's own rewrite runs and is
    checked on that tree, exactly as a proposal always was. Returns the label,
    detail, before/after values and proof lines, or None when the rewrite left
    the tree unchanged. Nothing is committed here; both deliveries (a pull
    request, or a direct commit) commit what this wrote.
    """
    verdict = verdicts[position]
    binding = verdict.binding
    assert verdict.identity is not None
    values = _values(verdict)
    _git(workspace, "switch", "--discard-changes", "-C", branch, base)
    _git(workspace, "clean", "-d", "--force", "--quiet")
    before: dict[str, str] = {}
    after: dict[str, str] = {}
    proof: list[str] = []
    details: list[str] = []
    if binding.klass == model.VENDORED:
        # The producer is read again: this tree starts from the live base, and
        # the copy is checked against the producer's own objects.
        try:
            command = vendored.copy(
                workspace,
                binding,
                verdict.identity.commit,
                producer_token,
            )
        except vendored.VendoredError as error:
            raise writer.ApplyError(str(error)) from error
        for path in binding.paths:
            before[path] = verdict.current or "an earlier state"
            after[path] = verdict.identity.commit
        details.append(
            f"copied {', '.join(binding.paths)} from {binding.producer} "
            f"{verdict.identity.commit}, then `{command}`"
        )
    elif binding.refresh is not None:
        # A library binding, or a contract with coupled carriers. The
        # lock moves first, so a refresh that fails or lands on the
        # wrong release blocks before any document field claims it.
        assert binding.lock is not None and binding.package is not None
        if binding.klass == "library":
            locked_before = verdict.current
            # A manifest pin caps the refresh: move it to the
            # release first (writer.pin_manifest). A contract's
            # declared refresh owns its own manifest pins.
            assert verdict.head is not None
            manifest_moves = writer.pin_manifest(
                workspace,
                binding,
                tag=verdict.head.tag,
                commit=verdict.identity.commit,
                version=verdict.identity.version,
            )
            if manifest_moves:
                details.append(
                    "moved the pyproject.toml pin (" + "; ".join(manifest_moves) + ")"
                )
        else:
            locked_before = locks.pinned(workspace, binding.lock, binding.package)
        command = writer.refresh(workspace, binding, verdict.identity.version)
        # The refresh is a declared command, not a guaranteed one. Read
        # the lock back: a command that moved the wrong package, or
        # followed a tag that has not moved, must not produce a pull
        # request claiming a version the lock does not pin.
        pinned = locks.pinned(workspace, binding.lock, binding.package)
        if not _satisfied(pinned, verdict.identity):
            raise writer.ApplyError(
                f"binding {binding.id}: {command!r} left {binding.lock} "
                f"pinning {pinned or 'nothing'}, not "
                f"{verdict.identity.version}"
            )
        before["lock"] = locked_before or ""
        after["lock"] = f"{binding.package}=={verdict.identity.version}"
        details.append(f"`{command}`")
    if binding.klass == "contract":
        fields_before, fields_after = writer.rewrite(
            workspace, binding, values, verdict.evidence
        )
        before.update(fields_before)
        after.update(fields_after)
        details.append(f"rewrote {binding.file}")
    if binding.klass == model.CORE_REF:
        # The revision moved to is the one evaluate qualified; the
        # narrowing is re-checked against the tree this branch holds.
        # A group moves every member's workflow in this one commit.
        members = [verdicts[p] for p in (position, *riders)]
        allowed: set[str] = set()
        for member in members:
            core_ref.edges(
                workspace,
                member.binding,
                core_ref.narrowing(bindings.consumer, member.binding),
            )
            moved = core_ref.rewrite(workspace, member.binding, verdict.identity.commit)
            key = "core" if not riders else f"core ({member.binding.file})"
            before[key] = member.current or ""
            after[key] = verdict.identity.commit
            details.append(
                f"advanced {moved} Core pin(s) in {member.binding.file} "
                f"to {verdict.identity.commit}"
            )
            allowed.add(str(member.binding.file))
        _only_changed(workspace, binding, allowed)
        # MC-A545 (b): on the tree this proposal holds, every core-ref
        # pin of the consumer equals the target, or nothing is proposed.
        proof = _core_ref_proof(
            workspace,
            [v.binding for v in verdicts if v.binding.klass == model.CORE_REF],
            verdict.identity.commit,
        )
    if binding.klass == model.CORE_SELF:
        before, after, proof = _write_core_self(
            workspace, binding, verdict.identity.commit, details
        )
    if binding.klass == model.WORKFLOW_ENV:
        # Every declared key moves in this one commit; the targets are
        # located and checked again on the tree this branch holds.
        assert verdict.target is not None
        try:
            moved_keys = workflow_env.rewrite(workspace, binding, verdict.target)
        except workflow_env.WorkflowEnvError as error:
            raise writer.ApplyError(str(error)) from error
        for target in binding.env:
            before[target.label] = verdict.current or ""
            after[target.label] = verdict.target
        details.append(f"moved {moved_keys} env value(s) to {verdict.target}")
        _only_changed(workspace, binding, {target.file for target in binding.env})
    if binding.klass == model.WORKFLOW_REF:
        # Every call and its paired input, if any, move together, located
        # and checked again on the tree this branch holds.
        assert verdict.target is not None
        try:
            pin = workflow_ref.locate(workspace, binding)
            workflow_ref.rewrite(workspace, binding, verdict.target)
        except workflow_ref.WorkflowRefError as error:
            raise writer.ApplyError(str(error)) from error
        moved_jobs: list[str] = []
        there: list[str] = []
        for call, each in zip(binding.calls, pin.calls, strict=True):
            label_uses = f"{binding.file} jobs.{call.job}"
            names = ["uses"]
            if call.input is not None:
                names.append(f"with.{call.input}")
            for name in names:
                before[f"{label_uses}.{name}"] = each.revision
                after[f"{label_uses}.{name}"] = verdict.target
            (there if each.revision == verdict.target else moved_jobs).append(
                label_uses
            )
        details.append(
            f"moved {', '.join(moved_jobs)} to {binding.producer} "
            f"{verdict.identity.tag} {verdict.target}"
            + (f" ({', '.join(there)} already there)" if there else "")
        )
        _only_changed(workspace, binding, {str(binding.file)})
    if not _git(workspace, "status", "--porcelain"):
        return None
    label = (
        "core-ref ("
        + ", ".join(verdicts[p].binding.id for p in (position, *riders))
        + ")"
        if riders
        else binding.id
    )
    return label, "; ".join(details), before, after, proof


def _write_core_self(
    workspace: pathlib.Path, binding: Binding, revision: str, details: list[str]
) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """Move every Core self-pin to ``revision`` and re-render what is generated.

    The hand-written workflows are rewritten by ``advance_core_action_pins``
    (the one parser of Core pins); the generated ones are rendered by their own
    tools from this checkout, with ``origin/main`` fetched so the promotion
    canary embeds the pull request's base pins as its base leg. The tree may
    then differ in exactly those files, every hand-written pin must equal
    ``revision``, and the canary must verify against itself (``render
    --check``), or nothing is proposed.
    """
    files = core_ref.self_files(workspace)
    before: dict[str, str] = {}
    after: dict[str, str] = {}
    for file in files:
        path = workspace / file
        text = path.read_text(encoding="utf-8")
        old = sorted({ref for _, _, ref in core_ref.PINS.edges(text)})
        rewritten, changed = core_ref.PINS.rewrite(text, revision)
        if changed:
            path.write_text(rewritten, encoding="utf-8")
            details.append(f"advanced {len(changed)} Core pin(s) in {file}")
        before[file] = ",".join(old)
        after[file] = revision
    _git(
        workspace,
        "fetch",
        "--quiet",
        "--no-tags",
        "origin",
        f"+refs/heads/{_BASE}:refs/remotes/origin/{_BASE}",
    )
    for tool, command in core_ref.SELF_RENDERERS:
        result = subprocess.run(
            [sys.executable, "-I", tool, command],
            cwd=workspace,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise writer.ApplyError(
                f"binding {binding.id}: {tool} {command} failed with "
                f"{result.returncode}: "
                f"{(result.stderr or result.stdout).strip()[:400] or 'no output'}"
            )
        details.append(f"`python3 {tool} {command}`")
    _only_changed(workspace, binding, set(files) | set(core_ref.SELF_GENERATED))
    lines = [
        f"Consistency proof: every hand-written Core self-pin equals `{revision}`."
    ]
    unequal = []
    for file in files:
        for number, surface, value in core_ref.PINS.edges(
            (workspace / file).read_text(encoding="utf-8")
        ):
            if value != revision:
                unequal.append(f"{file}:{number} {surface} pins {value}")
    if unequal:
        raise writer.ApplyError(
            f"binding {binding.id}: Core self-pins would be unequal ("
            + "; ".join(unequal)
            + ")"
        )
    lines.append(f"- {len(files)} workflow(s): " + ", ".join(f"`{f}`" for f in files))
    check = subprocess.run(
        [sys.executable, "-I", "tools/promotion_canary.py", "render", "--check"],
        cwd=workspace,
        capture_output=True,
        text=True,
        check=False,
    )
    if check.returncode != 0:
        raise writer.ApplyError(
            f"binding {binding.id}: the re-rendered promotion canary does not "
            f"verify: {(check.stderr or check.stdout).strip()[:400]}"
        )
    lines.append(
        f"- `{model.CORE_SELF_PROOF}` re-rendered and verified; it is this "
        "proposal's qualification and must pass on its head before the engine "
        "merges it"
    )
    return before, after, lines


#: The mutable compatibility tag that follows the qualified revision
#: (install-consumer-ci@v2 and the optional integration channel).
TAG = "v2"


def _advance_tag(
    workspace: pathlib.Path,
    token: str,
    target: str,
    tag_census: dict[str, Any] | None,
) -> tuple[bool, str]:
    """Move ``refs/tags/v2`` forward to ``target``, the qualified revision.

    The engine is the tag's routine writer (``.l9/release-plane.yaml``
    ``release_writers``; AGENTS.md section 86). The move is one Git refs API
    call with ``force: false``, so GitHub itself refuses anything but a
    fast-forward, and it is attempted only when every guard holds:

    * the current tag is an ancestor of ``target`` (forward only);
    * this run's census read every repository, and no ``@v2`` reference outside
      an archived repository names a surface that exists at the current tag and
      not at ``target`` (``census.v2_blockers``): a move breaks no consumer.

    Returns whether it moved and the sentence the report carries.
    """
    from . import census

    repository = model.CORE_REPOSITORY
    status, ref = _optional(f"{API}/repos/{repository}/git/ref/tags/{TAG}", token)
    current = (ref.get("object") or {}).get("sha") if isinstance(ref, dict) else None
    if status != 200 or not isinstance(current, str):
        return False, f"{TAG} not moved: the tag could not be read ({status})"
    if current == target:
        return False, f"{TAG} already names {target[:12]}"
    if tag_census is None:
        return False, f"{TAG} stays at {current[:12]}: no census was read this run"
    unread = tag_census.get("unreadable") or []
    if unread:
        return False, (
            f"{TAG} stays at {current[:12]}: the census could not read "
            f"{len(unread)} repositories, so their {TAG} references are unknown "
            f"({unread[0]})"
        )
    try:
        core_ref.fetch_revision(workspace, current)
        core_ref.fetch_revision(workspace, target)
    except core_ref.CoreRefError as error:
        return False, f"{TAG} stays at {current[:12]}: {error}"
    forward = remote._git(
        ["merge-base", "--is-ancestor", current, target], None, cwd=str(workspace)
    )
    if forward.returncode != 0:
        return False, (
            f"{TAG} stays at {current[:12]}: it is not an ancestor of "
            f"{target[:12]}, and the tag only moves forward"
        )
    blockers = census.v2_blockers(
        tag_census, census.CoreHistory(workspace, target), current, target
    )
    if blockers:
        return False, (
            f"{TAG} stays at {current[:12]}: moving it to {target[:12]} would "
            f"break {len(blockers)} reference(s): " + "; ".join(blockers[:5])
        )
    _request(
        "PATCH",
        f"{API}/repos/{repository}/git/refs/tags/{TAG}",
        token,
        {"sha": target, "force": False},
    )
    return True, f"{TAG} moved {current[:12]} -> {target[:12]}"


def _with_tag(
    workspace: pathlib.Path,
    token: str,
    verdict: Verdict,
    tag_census: dict[str, Any] | None,
) -> Verdict:
    """Core's own verdict, with what became of the ``v2`` tag.

    A request that fails blocks it. The pins did advance, but the leg has to be
    red: a tag that is left behind for good would otherwise look like a run that
    had nothing to move. The failure comes first, because the report shows only the
    beginning of a verdict's detail.
    """
    try:
        _, said = _advance_tag(workspace, token, str(verdict.target), tag_census)
    except writer.ApplyError as error:
        failed = f"moving {TAG} failed: {error}; {verdict.detail}"
        return dataclasses.replace(verdict, state=BLOCKED, detail=failed)
    return dataclasses.replace(verdict, detail=f"{verdict.detail}; {said}")


def _close_superseded(
    repository: str, token: str, binding: Binding, keep: str
) -> list[int]:
    """Close the engine's open proposals of ``binding`` for another candidate.

    One core-self proposal is open at a time, for the newest candidate: an
    older one would qualify, and then pin, a revision main has moved past. Their
    branches are left as they are (the engine reuses or replaces its own branch
    later).
    """
    closed: list[int] = []
    for number, segment, version, _ in _open_proposals(repository, token):
        if segment == binding.id and f"{_BRANCH_PREFIX}{segment}/{version}" != keep:
            _close(repository, token, number)
            closed.append(number)
    return closed


def _open_proposals(
    repository: str, token: str
) -> list[tuple[int, str, str, dict[str, Any]]]:
    """The engine's open proposals: number, binding (or group), version, all of it.

    Only pull requests whose head is the engine's own branch shape in
    ``repository`` and that a bot opened (``_shape_refusal``). All are read before
    the caller closes one, because closing shortens the pages still to come.
    """
    found: list[tuple[int, str, str, dict[str, Any]]] = []
    page = 1
    while True:
        _, listing = _request(
            "GET",
            f"{API}/repos/{repository}/pulls?state=open&base={_BASE}"
            f"&per_page=100&page={page}",
            token,
        )
        batch: list[Any] = listing if isinstance(listing, list) else []
        for pull in batch:
            if not isinstance(pull, dict) or not isinstance(pull.get("number"), int):
                continue
            if _shape_refusal(repository, pull) is None:
                ref = str(pull["head"]["ref"])[len(_BRANCH_PREFIX) :]
                segment, _, version = ref.partition("/")
                found.append((pull["number"], segment, version, pull))
        if len(batch) < 100:
            return found
        page += 1


def _close(repository: str, token: str, number: int) -> None:
    _request(
        "PATCH",
        f"{API}/repos/{repository}/pulls/{number}",
        token,
        {"state": "closed"},
    )


def _conflicts(repository: str, token: str, number: int) -> bool:
    """Whether GitHub says the pull request conflicts with its base.

    GitHub works that out once somebody asks, so an answer that is not ready
    (``mergeable`` is null) is asked for once more.
    """
    url = f"{API}/repos/{repository}/pulls/{number}"
    _, pull = _request("GET", url, token)
    if pull.get("mergeable") is None:
        _sleep(SETTLE_POLL_SECONDS)
        _, pull = _request("GET", url, token)
    return pull.get("mergeable") is False


def _on_main(
    repository: str,
    token: str,
    number: int,
    segment: str,
    version: str,
    verdicts: Sequence[Verdict],
) -> str | None:
    """How ``main`` already carries all that proposal ``number`` proposes; else None.

    Read from this run's own verdicts: ``converged`` and ``delivered`` say the pin
    is on ``main``. ``merged`` does not count here: that is this proposal itself,
    which GitHub closed. A group's members are the core-ref bindings whose files it
    changes, and each of them has to be there.
    """
    there = [
        verdict
        for verdict in verdicts
        if verdict.state in (CONVERGED, DELIVERED)
        and verdict.identity is not None
        and verdict.identity.version == version
    ]
    if segment != _GROUP_SEGMENT:
        return next((v.detail for v in there if v.binding.id == segment), None)
    members = {
        str(v.binding.file): v.detail
        for v in there
        if v.binding.klass == model.CORE_REF
    }
    files = _pull_files(repository, token, number) if members else []
    if not files or not set(files) <= set(members):
        return None
    return "; ".join(members[file] for file in sorted(files))


def _close_outdated(
    repository: str,
    token: str,
    verdicts: Sequence[Verdict],
    began: str,
    workspace: pathlib.Path,
    start: _Start | None,
) -> None:
    """Close the engine's open proposals that nobody should or can merge any more.

    A proposal waits for its checks, and in a held repository for a person.
    Meanwhile its binding can get another target, or ``main`` a change it
    conflicts with. Left open, it would then conflict with the branches made from
    ``main``, and Cursor-Governance's publish check refuses each of those that
    changes the same file (#2286 there, after the newer proposal #2295 was
    merged). The engine never rebuilds an open proposal, so a conflicting one
    would also keep its pin where it is: closed, the next run proposes it afresh.
    One whose whole target ``main`` already carries (``_on_main``) has nothing left
    to merge, conflict or not.

    Only the proposals of a binding whose target this run found on ``main`` or
    proposed are looked at. One is closed only if its branch is the engine's own
    (``_engine_owned``): the next run could not replace any other. One that does not
    conflict and was opened after ``began``, this run's start, stays: another run
    made it, possibly from a newer reading. This is housekeeping: a failure is
    printed, changes no verdict and does not keep the other proposals open.
    """
    targets: dict[str, tuple[str, str]] = {}
    for verdict in verdicts:
        if (
            verdict.identity is None
            or verdict.binding.klass == model.CORE_SELF
            or verdict.state not in (CONVERGED, PROPOSED, UNPROVEN, MERGED, DELIVERED)
        ):
            continue
        target = (verdict.identity.version, verdict.detail)
        targets[verdict.binding.id] = target
        if verdict.binding.klass == model.CORE_REF:
            targets[_GROUP_SEGMENT] = target
    if not targets:
        return
    try:
        proposals = _open_proposals(repository, token)
    except writer.ApplyError as error:
        print(f"out-of-date proposals: {error}", file=sys.stderr)
        return
    for number, segment, version, pull in proposals:
        if segment not in targets:
            continue
        wanted, detail = targets[segment]
        newer = str(pull.get("created_at") or "") > began
        if wanted != version:
            if newer:
                continue
            said = f"is out of date, the target is {wanted}"
            why = f"Out of date: `{segment}` targets `{wanted}` now ({detail})."
        else:
            said = "proposes the current target"
            why = (
                f"Conflicts with `{_BASE}`. If `{_BASE}` still lacks this pin, the "
                "next run proposes it afresh on this branch, in place of the commit "
                "it holds now."
            )
        try:
            if wanted == version and _conflicts(repository, token, number):
                said += f" but conflicts with {_BASE}"
            elif wanted == version:
                carried = (
                    None
                    if newer
                    else _on_main(repository, token, number, segment, version, verdicts)
                )
                if carried is None:
                    continue
                said += f", which {_BASE} already carries"
                why = (
                    f"Already on `{_BASE}`: `{segment}` is at `{version}` there, so "
                    f"nothing is left to merge ({carried}). This run read "
                    f"`{_BASE}` at {(start or _start(workspace)).commit}."
                )
            if (
                _engine_owned(
                    workspace,
                    pull["head"]["ref"],
                    str(pull["head"].get("sha")),
                    (start or _start(workspace)).commit,
                )
                is None
            ):
                said += "; left open: its branch may hold somebody's work"
            else:
                _close(repository, token, number)
                said += "; closed"
                _request(
                    "POST",
                    f"{API}/repos/{repository}/issues/{number}/comments",
                    token,
                    {
                        "body": f"{why}\n\nClosed by the binding engine. To keep "
                        "this pull request, push a commit of your own to its "
                        "branch, then reopen it."
                    },
                )
        except writer.ApplyError as error:
            said += f"; {error}"
        print(f"{segment}: #{number} {said}", file=sys.stderr)


def _pull_only(binding: Binding, consumer: str) -> bool:
    """Whether ``binding`` must reach its consumer as a pull request.

    Four kinds never take the direct path, whatever the delivery policy says:

    * a vendored binding: it changes the consumer's source code, so its CI must
      run, and a direct commit carries ``[skip ci]`` (AGENTS.md §94);
    * a core-self binding: Core's own pins define what the fleet runs, and the
      promotion canary qualifies them on a pull request (AGENTS.md §84);
    * a workflow-ref binding that follows the called file
      (``callee-last-change``): every target is a changed callee, and only a run
      on the proposal's head shows it still loads and starts in this caller;
    * a core-ref binding on one of Core's own engine callers (the factory's
      binding, release and settings schedules, ``core_ref.engine_caller``).
      A direct commit carries ``[skip ci]``, and GitHub runs no ``push``
      workflow for such a commit, so the scheduler's rerun-on-its-own-pin
      trigger would never fire and the new engine would wait a day. Those
      files arrive as pull requests today anyway (the factory's main is
      protected), so this adds no CI run.

    A release plane that cannot be read is answered "pull": the safe path.
    """
    if binding.klass in (model.CORE_SELF, model.VENDORED):
        return True
    if binding.klass == model.WORKFLOW_REF:
        source = binding.version_source
        return source is not None and source.kind == model.CALLEE_LAST_CHANGE
    if binding.klass != model.CORE_REF or binding.file is None:
        return False
    try:
        return core_ref.engine_caller(consumer, binding)
    except core_ref.CoreRefError:
        return True


def converge(
    bindings: Bindings,
    workspace: pathlib.Path,
    token: str,
    *,
    dry_run: bool,
    dispatch: bool = False,
    dispatch_token: str | None = None,
    deploy_repository: str = broker.DEPLOY_REPOSITORY,
    event: events.DeployedEvent | None = None,
    settle_wait: float = 0.0,
    producer_token: str | None = None,
    delivery: dict[str, str] | None = None,
    tag_census: dict[str, Any] | None = None,
) -> list[Verdict]:
    """Act on every binding, or, given an event, on exactly the ones it selects.

    ``tag_census`` is this run's ``census`` document. For Core, once its
    core-self binding is converged or merged, ``refs/tags/v2`` follows the
    qualified revision (``_advance_tag``); without a census it stays put.

    ``delivery`` maps a binding class to ``direct`` or ``pull``
    (``defaults.delivery``; the CLI passes the organization policy). Absent,
    every class takes the pull path. A repository in
    ``model.PULL_REQUEST_REPOSITORIES`` always does. A direct
    binding is delivered whatever its ``auto_pr``, ``auto_merge`` or
    ``requires_proof`` say; an open proposal it already has is still settled.

    An ``l9.deployed.v1`` event narrows the run to the bindings whose
    deployed-readiness source follows the deployed producer, and each of them
    must find the event's version at its readiness endpoint. With
    ``settle_wait`` above zero, every armed proposal this run opened or found
    unmerged is settled once its CI completes, within that many seconds
    (``_await_settle``).
    """
    began = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    waiting: list[tuple[list[int], int]] = []
    armed_here = bindings.consumer.lower() not in model.HELD_REPOSITORIES
    verdicts = [
        evaluate(
            binding,
            workspace,
            token,
            expected_version=event.version if event is not None else None,
            consumer=bindings.consumer,
            producer_token=producer_token,
        )
        for binding in (
            event.select(bindings) if event is not None else bindings.bindings
        )
    ]
    verdicts = _core_ref_consistency(verdicts)
    if dry_run:
        return verdicts
    if dispatch:
        for position, verdict in enumerate(list(verdicts)):
            binding = verdict.binding
            if binding.klass != "deployed" or verdict.request is None:
                continue
            assert verdict.identity is not None
            try:
                payload = broker.emit(
                    verdict.request,
                    consumer=bindings.consumer,
                    binding=binding,
                    producer=binding.producer,
                    commit=verdict.identity.commit,
                    token=dispatch_token or token,
                    repository=deploy_repository,
                )
            except broker.DispatchError as error:
                verdicts[position] = Verdict(
                    binding,
                    BLOCKED,
                    str(error),
                    current=verdict.current,
                    target=verdict.target,
                    head=verdict.head,
                    identity=verdict.identity,
                    request=verdict.request,
                )
                continue
            environment = str(payload["target"]["environment"])
            verdicts[position] = Verdict(
                binding,
                REQUESTED,
                f"dispatched {environment} for {verdict.identity.version} "
                f"({payload['idempotency_key']})",
                current=verdict.current,
                target=verdict.target,
                head=verdict.head,
                identity=verdict.identity,
                request=payload,
            )
    start: _Start | None = None
    groups = _core_ref_groups(verdicts)
    carried = {rider for riders in groups.values() for rider in riders}
    for position, verdict in enumerate(list(verdicts)):
        if verdict.state != DRIFTED:
            continue
        direct = (
            bindings.consumer.lower() not in model.PULL_REQUEST_REPOSITORIES
            and delivery is not None
            and delivery.get(verdict.binding.klass) == DIRECT
            and not _pull_only(verdict.binding, bindings.consumer)
        )
        if not direct and not verdict.binding.policy.auto_pr:
            continue
        if position in carried:
            # Proposed with its group's leading binding, below.
            continue
        riders = groups.get(position, [])
        binding = verdict.binding
        assert verdict.identity is not None
        branch = (
            f"l9/binding/core-ref/{verdict.identity.version}"
            if riders
            else f"l9/binding/{binding.id}/{verdict.identity.version}"
        )
        try:
            # The verdict was reached on the tree this run checked out. If
            # main has moved since, the target may already be there (a
            # proposal merged while this run was planning: template #131 /
            # #132). Re-check on live main before proposing anything.
            live = _live_main_converged(
                workspace, verdict, token, bindings.consumer, producer_token
            )
            if live is not None:
                verdicts[position] = live
                for rider in riders:
                    # The group's lead reached main, so its proposal merged;
                    # a member that did not is left for the next run to
                    # propose, visibly, rather than written without its group.
                    again = _live_main_converged(
                        workspace,
                        verdicts[rider],
                        token,
                        bindings.consumer,
                        producer_token,
                    )
                    verdicts[rider] = again or Verdict(
                        verdicts[rider].binding,
                        BLOCKED,
                        f"{_BASE} already pins {binding.id}'s target but not this "
                        "binding's; the next run proposes it",
                        current=verdicts[rider].current,
                        target=verdicts[rider].target,
                        head=verdicts[rider].head,
                        identity=verdicts[rider].identity,
                    )
                continue
            # A proposal for this release may already exist: an earlier run
            # pushed this branch and its pull request is still open (held for
            # review, or waiting on a gate). Rebuilding the branch from main
            # would make a new commit that the plain push below cannot land
            # (non-fast-forward), so every later run would block on a binding
            # that is already proposed. The existing proposal is the answer:
            # report it and write nothing — no commit, no push, no pull
            # request. A branch with no open pull request is not one the
            # engine may take over blindly, so unless the branch is provably the
            # engine's own (``_engine_owned``) it blocks and names the branch
            # instead of failing at the push. An engine-owned branch is reused
            # or replaced below, under a lease on the tip read here.
            if binding.klass == model.CORE_SELF:
                superseded = _close_superseded(
                    bindings.consumer, token, binding, branch
                )
                if superseded:
                    details_closed = ", ".join(f"#{n}" for n in superseded)
                    print(
                        f"{binding.id}: closed superseded proposal(s) "
                        f"{details_closed} for candidate {verdict.identity.version}",
                        file=sys.stderr,
                    )
            tip = _remote_branch(workspace, branch)
            owned: str | None = None
            if tip is not None:
                pull = _open_pull(bindings.consumer, token, branch)
                if pull is not None:
                    detail = (
                        f"#{pull.get('number')} already proposes "
                        f"{verdict.identity.version} on {branch}; nothing written"
                    )
                    state = PROPOSED
                    merging = [verdicts[p].binding for p in (position, *riders)]
                    if isinstance(pull.get("number"), int) and all(
                        member.policy.auto_merge for member in merging
                    ):
                        # MC-A545: the open proposal is the one to merge, once
                        # the mechanical gate holds on its live head.
                        merged, why = _settle(
                            bindings.consumer, token, pull["number"], merging
                        )
                        state = MERGED if merged else _waiting_state(why)
                        if state == PROPOSED:
                            detail = f"{detail}; {why}"
                        else:
                            detail = why
                        if state == PROPOSED and armed_here:
                            waiting.append(([position, *riders], pull["number"]))
                    _mirror(verdicts, [position, *riders], state, detail)
                    continue
                if start is None:
                    start = _start(workspace)
                # A direct delivery writes no branch, so a leftover proposal
                # branch with no open pull request is neither reused nor
                # touched; only the pull path must own it first.
                owned = (
                    _OWNED_BEHIND
                    if direct
                    else _engine_owned(workspace, branch, tip, start.commit)
                )
                if owned is None:
                    _mirror(
                        verdicts,
                        [position, *riders],
                        BLOCKED,
                        f"origin already holds {branch} at {tip[:12]} with no "
                        "open pull request, and it is not proven to be the "
                        "engine's own; the engine never overwrites foreign "
                        "work, so that branch must be removed or its pull "
                        "request reopened",
                    )
                    continue
            # Every proposal starts from the commit the run checked out, in a
            # tree holding nothing but what that commit holds. Without a start
            # point, the second binding's branch began at the first binding's
            # commit and its pull request proposed both; a refresh that failed
            # mid-way left files the next binding's `add --all` committed. The
            # start state is recorded once, before the first write, and a tree
            # that was already dirty then blocks every write: the engine never
            # discards changes it did not make.
            if start is None:
                start = _start(workspace)
            if start.dirty:
                raise writer.ApplyError(
                    "the workspace had uncommitted changes before any binding "
                    f"was written ({start.dirty}); a proposal carries only its "
                    "own change"
                )
            if direct:
                # PIN-DIRECT: one commit on the default branch, no branch and
                # no pull request; the next binding starts from where it landed.
                try:
                    landed = _deliver_direct(
                        workspace,
                        verdicts,
                        position,
                        riders,
                        bindings,
                        token,
                        producer_token,
                        start.commit,
                        branch,
                    )
                except _DirectRefused as refusal:
                    # F-686-1: a protected default branch takes no direct
                    # commit from the engine. The same change goes through
                    # the guarded pull path below, under the binding's own
                    # policy (auto_pr, requires_proof, auto_merge: MC-A545).
                    # Protection is never bypassed and nothing was written.
                    members = [verdicts[p].binding for p in (position, *riders)]
                    if not all(member.policy.auto_pr for member in members):
                        _mirror(
                            verdicts,
                            [position, *riders],
                            BLOCKED,
                            f"{refusal}; the binding allows no proposal "
                            "(auto_pr: false), so nothing was delivered",
                        )
                        continue
                    if tip is not None:
                        owned = _engine_owned(workspace, branch, tip, start.commit)
                        if owned is None:
                            _mirror(
                                verdicts,
                                [position, *riders],
                                BLOCKED,
                                f"{refusal}; origin already holds {branch} at "
                                f"{tip[:12]} with no open pull request, and it "
                                "is not proven to be the engine's own, so no "
                                "proposal was written either",
                            )
                            continue
                else:
                    start = _Start(landed, start.dirty)
                    continue
            written = _write_change(
                workspace,
                verdicts,
                position,
                riders,
                bindings,
                start.commit,
                branch,
                producer_token,
            )
            if written is None:
                _mirror(
                    verdicts,
                    [position, *riders],
                    BLOCKED,
                    "the refresh produced no change, so the lock still drifts",
                )
                continue
            label, detail, before, after, proof = written
            _git(workspace, "add", "--all")
            _git(
                workspace,
                *IDENTITY,
                "commit",
                "-m",
                f"chore(binding): {label} -> {verdict.identity.version} "
                f"({verdict.head.tag if verdict.head else ''})",
                "-m",
                detail,
            )
            reused = False
            if tip is None or owned == _OWNED_BEHIND:
                # No branch, or one the new commit fast-forwards: a plain push.
                _git(workspace, "push", "-u", "origin", branch)
            elif (
                _git(workspace, "rev-parse", f"{tip}^{{tree}}")
                == _git(workspace, "rev-parse", "HEAD^{tree}")
                and _git(workspace, "rev-parse", f"{tip}^") == start.commit
            ):
                # The engine's own proposal of exactly this change on exactly
                # this base: reuse it as pushed, write nothing to origin.
                reused = True
            else:
                # The engine's own proposal, stale (another base or content):
                # replace it, leased on the tip read above, so a branch that
                # moved since (anyone's push) refuses instead of being lost.
                _git(
                    workspace,
                    "push",
                    f"--force-with-lease=refs/heads/{branch}:{tip}",
                    "-u",
                    "origin",
                    branch,
                )
            body = _body(verdict, before, after, proof)
            # MC-A552: a refresh that appends to a consumer's append-only root
            # file (Cursor-Governance's memory pin records in AGENTS.md and
            # CANONICAL_LAW.md) needs the consumer's protected-root stamp in
            # the body, or its root-file gate fails the proposal.
            changed = _git(
                workspace, "diff", "--name-only", start.commit, "HEAD"
            ).splitlines()
            stamp = root_files.stamp_for(workspace, changed)
            if stamp is not None:
                body = (
                    f"{stamp}\n\nThis proposal appends to append-only root "
                    "file(s): "
                    + ", ".join(
                        f"`{path}`" for path in root_files.touched(workspace, changed)
                    )
                    + ".\n\n"
                    + body
                )
            pull = _pr(
                bindings.consumer,
                token,
                branch,
                _BASE,
                f"chore(binding): {label} -> {verdict.identity.version}",
                body,
            )
            armed = (
                all(verdicts[p].binding.policy.auto_merge for p in (position, *riders))
                and bindings.consumer.lower() not in model.HELD_REPOSITORIES
            )
            verdicts[position] = Verdict(
                binding,
                PROPOSED,
                f"opened #{pull.get('number')} for {verdict.identity.version}"
                + (
                    f" from the engine's existing {branch} at {tip[:12]}"
                    if reused and tip is not None
                    else (
                        f" (replaced the engine's stale {branch} at {tip[:12]})"
                        if tip is not None and owned == _OWNED_STALE
                        else ""
                    )
                )
                + (
                    " (auto-merge armed: the engine merges it once every "
                    "required check is green on its live head and it is "
                    "current with its base)"
                    if armed
                    else ""
                ),
                current=verdict.current,
                target=verdict.target,
                head=verdict.head,
                identity=verdict.identity,
            )
            _mirror(
                verdicts,
                riders,
                PROPOSED,
                f"opened #{pull.get('number')} for {verdict.identity.version} "
                f"with {binding.id}",
            )
            if armed and isinstance(pull.get("number"), int):
                waiting.append(([position, *riders], pull["number"]))
        except (writer.ApplyError, locks.LockUnreadable) as error:
            _mirror(verdicts, [position, *riders], BLOCKED, str(error))
    if settle_wait > 0 and waiting:
        _await_settle(verdicts, waiting, bindings, token, settle_wait)
    _close_outdated(bindings.consumer, token, verdicts, began, workspace, start)
    if bindings.consumer.lower() == model.CORE_REPOSITORY.lower():
        for position, verdict in enumerate(verdicts):
            if verdict.binding.klass != model.CORE_SELF:
                continue
            if verdict.state not in (CONVERGED, MERGED) or not verdict.target:
                continue
            verdicts[position] = _with_tag(workspace, token, verdict, tag_census)
    return verdicts


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="l9-bindings")
    parser.add_argument("--workspace", type=pathlib.Path, default=pathlib.Path.cwd())
    parser.add_argument(
        "--token", default=None, help="GitHub token (default: $GITHUB_TOKEN)"
    )
    parser.add_argument(
        "--producer-token",
        default=None,
        help=(
            f"read-only token for workflow-ref producers (default: "
            f"${PRODUCER_TOKEN_VARIABLE}); used only to read the producer, "
            "never for a consumer write. Absent, the producer is read "
            "anonymously"
        ),
    )
    parser.add_argument(
        "--consumer",
        default=None,
        help=(
            "owner/name of the checked-out consumer, so organization defaults "
            "(.l9/binding-defaults.yaml) apply when it declares no "
            ".l9/bindings.yaml; must match that file's consumer when it does"
        ),
    )
    stages = parser.add_subparsers(dest="stage", required=True)
    event_help = (
        f"read an {events.EVENT_TYPE} event (dispatch body or webhook payload) "
        "from standard input: act only on the deployed-readiness bindings that "
        "follow its repository, and only where the readiness endpoint reports "
        "its version"
    )
    plan = stages.add_parser("plan", help="report drift; write nothing")
    plan.add_argument("--json", action="store_true")
    plan.add_argument("--event", action="store_true", help=event_help)
    run = stages.add_parser("converge", help="open the pull requests drift requires")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--event", action="store_true", help=event_help)
    run.add_argument(
        "--dispatch",
        action="store_true",
        help=(
            "also emit l9.release.requested.v2 for deployed bindings whose "
            "release publishes a valid deployment-request.json"
        ),
    )
    run.add_argument(
        "--dispatch-token",
        default=None,
        help=(
            "token authorized to dispatch to the deployment repository "
            "(default: --token; it needs contents: write on that repository)"
        ),
    )
    run.add_argument(
        "--deploy-repository",
        default=broker.DEPLOY_REPOSITORY,
        help=f"the repository that executes requests (default: {broker.DEPLOY_REPOSITORY})",
    )
    run.add_argument("--json", action="store_true")
    run.add_argument(
        "--report",
        type=pathlib.Path,
        default=None,
        help="also write this leg's verdicts as JSON here, for the run's report",
    )
    run.add_argument(
        "--census",
        type=pathlib.Path,
        default=None,
        help=(
            "this run's census document (l9.binding-census/v1); for Core, the "
            "v2 tag follows the qualified revision only when one is given"
        ),
    )
    run.add_argument(
        "--settle-wait",
        # Text, validated in main: the workflow passes "$SETTLE_WAIT", which
        # tests/workflows/test_binding_converge_cli_args.py parses literally.
        default="0",
        metavar="SECONDS",
        help=(
            "after proposing, wait up to SECONDS for each armed proposal's CI "
            "and merge it through the gate once it is clean (default 0: settle "
            "only on a later run)"
        ),
    )
    settling = stages.add_parser(
        "settle",
        help=(
            "merge one open binding proposal that passes the gate (no planning, "
            "no proposals); anything else is left untouched"
        ),
    )
    settling.add_argument(
        "--pr", type=int, required=True, help="the consumer pull request number"
    )
    settling.add_argument("--json", action="store_true")
    found = stages.add_parser(
        "discover", help="list the repositories that declare a binding"
    )
    found.add_argument("--org", required=True)
    counted = stages.add_parser(
        "census",
        help=(
            "classify every Quantum-L9 uses: reference in the organization "
            "(l9.binding-census/v1); read only"
        ),
    )
    counted.add_argument("--org", required=True)
    counted.add_argument("--out", type=pathlib.Path, help="also write the JSON here")
    counted.add_argument("--json", action="store_true")
    reporting = stages.add_parser(
        "report",
        help="merge the census and every leg's verdicts (l9.binding-convergence/v1)",
    )
    reporting.add_argument("--census", type=pathlib.Path, default=None)
    reporting.add_argument("--verdicts", type=pathlib.Path, required=True)
    reporting.add_argument("--out", type=pathlib.Path, default=None)
    reporting.add_argument(
        "--change-impact-from",
        default=None,
        metavar="OWNER/NAME",
        help="set Topology's change impact, published by this repository's runs, "
        "beside each commit pin (impact.py; advisory)",
    )
    stages.add_parser("validate", help="parse and validate the declared bindings")
    stages.add_parser(
        "producers",
        help=(
            "list, as JSON, the producer repositories of this consumer's "
            "Core-admitted workflow-ref bindings (the scope of the producer "
            "read token)"
        ),
    )
    return parser


class PathRefused(writer.ApplyError):
    """A CLI-named file lies outside the directories the engine may use."""


def _confined(path: pathlib.Path) -> pathlib.Path:
    """``path`` resolved, refused unless it lies under an allowed directory.

    The engine's file options (``--census``, ``--report``, ``--out``,
    ``--verdicts``) name files the workflow writes under ``$RUNNER_TEMP``. A
    path must resolve inside the working directory, the system temp directory
    or the runner's temp directory; anything that escapes them is refused,
    never read or written (the rule of ``tools/l9_release/runner.py``
    ``_confined``).
    """
    resolved = pathlib.Path(os.path.realpath(path))
    roots = [pathlib.Path.cwd(), pathlib.Path(tempfile.gettempdir())]
    runner_temp = os.environ.get("RUNNER_TEMP", "")
    if runner_temp:
        roots.append(pathlib.Path(runner_temp))
    for root in roots:
        base = pathlib.Path(os.path.realpath(root))
        if resolved == base or resolved.is_relative_to(base):
            return resolved
    raise PathRefused(f"{path} is outside the working and temp directories")


def _read_census(path: pathlib.Path | None) -> dict[str, Any] | None:
    """The census document at ``path``; None when absent, unreadable or refused."""
    if path is None:
        return None
    from . import census

    try:
        document = json.loads(_confined(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, PathRefused):
        return None
    # A failed census leaves a marker with another schema: no census.
    if not isinstance(document, dict) or document.get("schema") != census.SCHEMA:
        return None
    return document


def _qualified_here() -> str:
    """The one Core revision this engine checkout's org-ci.yml pins."""
    text = (core_ref.ROOT / core_ref.QUALIFIED_WORKFLOW).read_text(encoding="utf-8")
    revisions = {reference for _, _, reference in core_ref.PINS.edges(text)}
    if len(revisions) != 1:
        raise core_ref.CoreRefError(
            f"{core_ref.QUALIFIED_WORKFLOW} pins Core at {len(revisions)} revisions"
        )
    return revisions.pop()


def _census_main(arguments: argparse.Namespace, token: str) -> int:
    """``census``: read the organization, print the classified references."""
    from . import census

    if not token:
        print("bindings: census needs a token", file=sys.stderr)
        return 2
    try:
        history = census.CoreHistory(core_ref.ROOT, _qualified_here())
        document = census.run(
            arguments.org, token, _optional, census.Admissions.load(), history
        )
    except (
        core_ref.CoreRefError,
        defaults.DefaultsInvalid,
        writer.ApplyError,
    ) as error:
        print(f"bindings: census: {error}", file=sys.stderr)
        return 2
    if arguments.out is not None:
        try:
            out = _confined(arguments.out)
        except PathRefused as error:
            print(f"bindings: census: {error}", file=sys.stderr)
            return 2
        out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    if arguments.json:
        print(json.dumps(document, indent=2))
    else:
        for line in census.table(document):
            print(line)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    token = arguments.token or os.environ.get("GITHUB_TOKEN") or ""
    # Taken out of the environment: a binding's declared refresh is the consumer's
    # own code and inherits it, and it has no use for another repository's token.
    from_environment = os.environ.pop(PRODUCER_TOKEN_VARIABLE, None)
    producer_token = arguments.producer_token or from_environment or None
    if arguments.stage == "census":
        return _census_main(arguments, token)
    if arguments.stage == "report":
        from . import impact, report

        def read(url: str, read_token: str) -> tuple[int, Any]:
            # A failed read degrades the report (an unknown age, an unreadable
            # count) and never fails it: the report only fails on its gate.
            try:
                return _optional(url, read_token)
            except writer.ApplyError:
                return 599, {}

        try:
            verdict_folder = _confined(arguments.verdicts)
            out = _confined(arguments.out) if arguments.out is not None else None
        except PathRefused as error:
            print(f"bindings: report: {error}", file=sys.stderr)
            return 2
        document = report.build(
            _read_census(arguments.census), verdict_folder, token, read
        )
        if arguments.change_impact_from:
            impact.annotate(
                document,
                impact.collect(arguments.change_impact_from, impact.github(token)),
            )
        if out is not None:
            out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        for line in [*report.lines(document), *impact.lines(document)]:
            print(line)
        return 1 if report.failed(document) else 0
    if arguments.stage == "discover":
        if not token:
            print("bindings: discover needs a token", file=sys.stderr)
            return 2
        try:
            print(json.dumps(discover(arguments.org, token)))
        except writer.ApplyError as error:
            print(f"bindings: {error}", file=sys.stderr)
            return 2
        return 0
    try:
        bindings = defaults.resolve(arguments.consumer, arguments.workspace)
    except model.BindingsInvalid as error:
        print(f"bindings: {error}", file=sys.stderr)
        return 1
    if bindings is None and arguments.stage == "producers":
        print("[]")
        return 0
    if bindings is None:
        print(
            "bindings: none declared or derived (.l9/bindings.yaml is absent "
            "and no organization default applies)"
        )
        return 0
    if arguments.stage == "validate":
        print(f"bindings: {len(bindings.bindings)} declared for {bindings.consumer}")
        for entry in bindings.rejected:
            print(f"bindings: {INVALID} {entry.label}: {entry.reason}", file=sys.stderr)
        return 1 if bindings.rejected else 0
    if arguments.stage == "producers":
        # Only valid bindings scope the producer token; the converge stage
        # that follows reports every rejected one and fails the run.
        print(json.dumps(workflow_ref.producers(bindings)))
        return 0
    if arguments.stage == "settle":
        if not token:
            print("bindings: settle needs a token", file=sys.stderr)
            return 2
        if arguments.pr <= 0:
            print("bindings: --pr must be a positive number", file=sys.stderr)
            return 1
        outcome = settle(bindings, token, arguments.pr)
        if arguments.json:
            print(json.dumps(outcome.as_dict(), indent=2))
        else:
            members = ",".join(outcome.members) or "-"
            print(f"{members:<12} {outcome.state:<10} {outcome.detail}")
        # Same codes as converge: a proposal still waiting on its gate is
        # drift that remains (3); one that is not ours needs nothing (0).
        if outcome.state == BLOCKED:
            return 2
        if outcome.state in (PROPOSED, UNPROVEN):
            return 3
        return 0
    event: events.DeployedEvent | None = None
    if getattr(arguments, "event", False):
        try:
            event = events.read(sys.stdin)
        except events.EventInvalid as error:
            print(f"bindings: {error}", file=sys.stderr)
            return 1
    if arguments.stage == "plan":
        selected = event.select(bindings) if event is not None else bindings.bindings
        verdicts = [
            evaluate(
                b,
                arguments.workspace,
                token,
                expected_version=event.version if event is not None else None,
                consumer=bindings.consumer,
                producer_token=producer_token,
            )
            for b in selected
        ]
        verdicts = _core_ref_consistency(verdicts)
    else:
        if not token:
            print("bindings: converge needs a token", file=sys.stderr)
            return 2
        settle_wait = _settle_wait(str(arguments.settle_wait))
        if settle_wait is None:
            print(
                f"bindings: --settle-wait must be 0..{MAX_SETTLE_WAIT:g} seconds",
                file=sys.stderr,
            )
            return 1
        verdicts = converge(
            bindings,
            arguments.workspace,
            token,
            dry_run=arguments.dry_run,
            dispatch=arguments.dispatch,
            dispatch_token=arguments.dispatch_token,
            deploy_repository=arguments.deploy_repository,
            event=event,
            settle_wait=settle_wait,
            producer_token=producer_token,
            # The organization's delivery policy, read from the engine's own
            # checkout (.l9/binding-defaults.yaml `delivery`).
            delivery=defaults.delivery(),
            tag_census=_read_census(arguments.census),
        )
    report_path = getattr(arguments, "report", None)
    if report_path is not None:
        # Confined before writing (the leg names a file under $RUNNER_TEMP).
        try:
            report_path = _confined(report_path)
        except PathRefused as error:
            print(f"bindings: --report: {error}", file=sys.stderr)
            return 2
        # The leg's evidence for the run's convergence report (report.py):
        # what the table below prints, as data, whatever the exit code.
        report_path.write_text(
            json.dumps(
                {
                    "consumer": bindings.consumer,
                    "verdicts": [verdict.as_dict() for verdict in verdicts]
                    + [entry.as_dict() for entry in bindings.rejected],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    if event is not None and not verdicts and not arguments.json:
        print(
            f"bindings: no binding of {bindings.consumer} follows the deployed "
            f"version of {event.repository} ({event.environment})"
        )
    if arguments.json:
        print(
            json.dumps(
                [verdict.as_dict() for verdict in verdicts]
                + [entry.as_dict() for entry in bindings.rejected],
                indent=2,
            )
        )
    else:
        for verdict in verdicts:
            print(
                f"{verdict.binding.id:<12} {verdict.state:<10} "
                f"{verdict.current or '-':<12} -> {verdict.target or '-':<12} "
                f"{verdict.detail}"
            )
        for entry in bindings.rejected:
            print(f"{entry.id or entry.label:<12} {INVALID:<10} {entry.reason}")
    for entry in bindings.rejected:
        print(f"bindings: {INVALID} {entry.label}: {entry.reason}", file=sys.stderr)
    states = {verdict.state for verdict in verdicts}
    # A rejected binding is an error, never drift: exit 2, which the converge
    # workflow reports as a failure (only 0 and 3 pass), after every valid
    # binding has converged.
    if BLOCKED in states or bindings.rejected:
        return 2
    if DRIFTED in states:
        return 3
    return 0

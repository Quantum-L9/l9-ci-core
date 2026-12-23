"""``plan``: decide what a release push still has to publish.

Publication has four independent side effects — the immutable exact tag, the
GitHub Release, the release assets, and (when declared) the maintained major
tag. They are decided separately so a rerun after a partial publication
finishes exactly what is missing instead of concluding it is done. This
generalises l9-meta-injector's ``release-state.js`` (its ADR-050), adding the
asset side effect.

:func:`decide` is pure: every input is an observation, so each partial
boundary is testable without a remote. :func:`observe` gathers those
observations and performs no write.
"""

from __future__ import annotations

import pathlib
from dataclasses import asdict, dataclass

from . import gitops
from .config import ReleaseConfig, config_at, read_release_version
from .errors import ReleaseRefused
from .github import GitHubReleases
from .identity import (
    ReleaseIdentity,
    changelog_section,
    exact_tag_message,
    exact_tag_version,
    parse_version,
    release_identity,
)

SUMS = "SHA256SUMS"


@dataclass(frozen=True)
class Observed:
    head: str
    version: str
    tags: dict[str, str]
    major_tag_version: str | None
    release_exists: bool
    release_assets: tuple[str, ...]
    major_declared: bool


@dataclass(frozen=True)
class Plan:
    #: The commit the release is made from: the one planned, the tagged commit of
    #: an interrupted publication (:func:`_resume`), or the one before a head whose
    #: tag would start no workflow (:func:`_before_a_silent_head`).
    commit: str
    version: str
    exact_tag: str
    major_tag: str | None
    is_release_commit: bool
    create_tag: bool
    create_release: bool
    upload_assets: bool
    advance_major: bool
    major_verdict: str
    previous_major_sha: str | None
    work_pending: bool
    reason: str

    def outputs(self) -> dict[str, str]:
        fields = asdict(self)
        return {
            key: (
                ""
                if value is None
                else str(value).lower()
                if isinstance(value, bool)
                else str(value)
            )
            for key, value in fields.items()
        }


def decide(observed: Observed) -> Plan:
    identity: ReleaseIdentity = release_identity(observed.version)
    exact = observed.tags.get(identity.exact_tag)
    major_name = identity.major_tag if observed.major_declared else None
    nothing = Plan(
        commit=observed.head,
        version=identity.version,
        exact_tag=identity.exact_tag,
        major_tag=major_name,
        is_release_commit=False,
        create_tag=False,
        create_release=False,
        upload_assets=False,
        advance_major=False,
        major_verdict="hold",
        previous_major_sha=None,
        work_pending=False,
        reason="",
    )

    # An exact tag elsewhere: this version was released from another commit.
    # Exact tags are immutable provenance, never moved; this push is simply
    # not a version bump.
    if exact is not None and exact != observed.head:
        return _with(
            nothing,
            reason=(
                f"{identity.exact_tag} already exists at {exact}; this push is not a "
                "new release"
            ),
        )

    if exact is None:
        latest = _latest(observed.tags)
        if latest is not None and not identity.key > latest:
            raise ReleaseRefused(
                f"version {identity.version} is not ahead of the latest release "
                f"v{'.'.join(map(str, latest))}"
            )

    create_tag = exact is None
    create_release = not observed.release_exists
    upload_assets = not observed.release_exists or SUMS not in observed.release_assets

    verdict = "hold"
    previous: str | None = None
    if observed.major_declared:
        current = observed.tags.get(identity.major_tag)
        previous = current
        if current is None:
            verdict = "create"
        elif current == observed.head:
            verdict = "hold"
        else:
            if observed.major_tag_version is None:
                raise ReleaseRefused(
                    f"cannot read the version at {identity.major_tag} ({current})"
                )
            prior = parse_version(observed.major_tag_version)
            if prior < identity.key:
                verdict = "advance"
            elif prior == identity.key:
                verdict = "hold"
            else:
                raise ReleaseRefused(
                    f"{identity.major_tag} is at {observed.major_tag_version}, ahead "
                    f"of {identity.version}; refusing to move it back"
                )
    advance_major = verdict in {"create", "advance"}
    outstanding = [
        label
        for label, flag in (
            ("exact tag", create_tag),
            ("GitHub Release", create_release),
            ("assets", upload_assets),
            ("major tag", advance_major),
        )
        if flag
    ]
    return Plan(
        commit=observed.head,
        version=identity.version,
        exact_tag=identity.exact_tag,
        major_tag=major_name,
        is_release_commit=True,
        create_tag=create_tag,
        create_release=create_release,
        upload_assets=upload_assets,
        advance_major=advance_major,
        major_verdict=verdict,
        previous_major_sha=previous if advance_major else None,
        work_pending=bool(outstanding),
        reason=("outstanding: " + ", ".join(outstanding))
        if outstanding
        else "the release is already complete at this commit",
    )


def _latest(tags: dict[str, str]) -> tuple[int, int, int] | None:
    """The highest version any exact tag names."""

    keys = [key for name in tags if (key := exact_tag_version(name)) is not None]
    return max(keys, default=None)


def _with(plan: Plan, *, reason: str) -> Plan:
    data = asdict(plan)
    data["reason"] = reason
    return Plan(**data)


def observe(
    workspace: pathlib.Path,
    config: ReleaseConfig,
    commit: str,
    remote: str,
    releases: GitHubReleases,
) -> Observed:
    version = read_release_version(workspace, config, commit)
    identity = release_identity(version)
    tags = gitops.remote_tags(workspace, remote)
    major_version: str | None = None
    major_sha = tags.get(identity.major_tag) if config.major_tag else None
    if major_sha is not None and major_sha != commit:
        gitops.fetch_commit(workspace, remote, major_sha)
        # Refuses (absent_at_ref) when the major tag predates version_path;
        # the forward-only proof is never made from another file.
        major_version = read_release_version(workspace, config, major_sha)
    exact = tags.get(identity.exact_tag)
    release = None
    if exact is None or exact == commit:
        release = releases.get_by_tag(identity.exact_tag)
    return Observed(
        head=commit,
        version=version,
        tags=tags,
        major_tag_version=major_version,
        release_exists=release is not None,
        release_assets=tuple(release.uploaded()) if release else (),
        major_declared=config.major_tag,
    )


def _tagged_declaration(
    workspace: pathlib.Path,
    remote: str,
    repository: str,
    observed: Observed,
    tag: str,
) -> ReleaseConfig:
    """The declaration at the commit ``tag`` names, once the tag is proven to be
    this engine's release tag for this version on this branch, with no later
    version tagged; refused otherwise."""

    tagged = observed.tags[tag]
    if _latest(observed.tags) != release_identity(observed.version).key:
        raise ReleaseRefused("a later version is already tagged")
    message = gitops.tag_message(workspace, remote, tag)
    foreign = ReleaseRefused(
        f"{tag} does not carry the message this engine writes for {repository} "
        f"{observed.version}"
    )
    # Nothing at the tagged commit is read before its tag looks like this
    # engine's. Only the date is still open: that commit's CHANGELOG carries it.
    opening, closing = exact_tag_message(
        repository, observed.version, "\0", tagged
    ).split("\0")
    if message is None or not (
        message.startswith(opening) and message.endswith(closing)
    ):
        raise foreign
    if not gitops.is_ancestor(workspace, tagged, observed.head):
        raise ReleaseRefused(f"this checkout does not show {tagged} on this branch")
    config = config_at(workspace, tagged)
    version = read_release_version(workspace, config, tagged)
    section = changelog_section(
        gitops.file_at(workspace, tagged, config.changelog), version
    )
    if version != observed.version or message != exact_tag_message(
        repository, version, section.date, tagged
    ):
        raise foreign
    return config


def _resume(
    workspace: pathlib.Path,
    remote: str,
    releases: GitHubReleases,
    observed: Observed,
    elsewhere: Plan,
) -> Plan:
    """Finish a publication that stopped after its exact tag, where it stopped.

    ``publish`` pushes the exact tag first and uploads ``SHA256SUMS`` as the last
    asset. When it stops in between and the default branch moves on, the new head
    sees only that its version is tagged elsewhere, and nothing would finish the
    release. The plan is then for the tagged commit, under that commit's own
    declaration; the tag never moves. A tag this engine did not write is not a
    release to finish: the plan stays "nothing to do" and says why.
    """

    tag = elsewhere.exact_tag
    tagged = observed.tags[tag]
    release = releases.get_by_tag(tag)
    if release is not None and SUMS in release.uploaded():
        major = elsewhere.major_tag
        if major is None or observed.tags.get(major) == tagged:
            return elsewhere
        # A stop just before the major tag moved and a major tag moved back on
        # purpose look the same from here: it is reported, never moved.
        return _with(
            elsewhere,
            reason=(
                f"{elsewhere.reason}; {major} is not at that commit, and the next "
                "release moves it"
            ),
        )
    try:
        config = _tagged_declaration(
            workspace, remote, releases.repository, observed, tag
        )
        resumed = decide(observe(workspace, config, tagged, remote, releases))
    except ReleaseRefused as refusal:
        # One line: the reason is a workflow output.
        why = " ".join(str(refusal).split())
        return _with(
            elsewhere,
            reason=(
                f"{elsewhere.reason}; its GitHub Release is not complete, and it is "
                f"not resumed: {why}"
            ),
        )
    if not resumed.work_pending:
        return elsewhere
    return _with(
        resumed, reason=f"resuming {tag} at {resumed.commit}; {resumed.reason}"
    )


def _before_a_silent_head(
    workspace: pathlib.Path,
    remote: str,
    releases: GitHubReleases,
    observed: Observed,
    decided: Plan,
) -> Plan:
    """Tag a commit whose tag starts workflows, when the head's would start none.

    A repository that publishes or deploys does so in the workflow its exact tag
    starts. GitHub starts none when the tagged commit's message says so, as the
    binding engine's direct pin commits do (``l9_bindings.converge.SKIP_CI``): the
    release would look complete and nothing would be deployed. The release is then
    made from the newest commit before them that is this version already. Without
    one the head stays, because a release may need no workflow, and the plan says so.
    """

    head = observed.head
    earlier = gitops.newest_starting_workflows(workspace, head)
    if earlier == head:
        return decided
    silent = f"the message of {head} keeps GitHub from starting a tag's workflows"
    try:
        if earlier is None:
            raise ReleaseRefused("this checkout shows no commit before it to release")
        config = config_at(workspace, earlier)
        before = observe(workspace, config, earlier, remote, releases)
        if before.version != observed.version:
            raise ReleaseRefused(f"{earlier} before it is version {before.version}")
        changelog_section(
            gitops.file_at(workspace, earlier, config.changelog), before.version
        )
        planned = decide(before)
    except ReleaseRefused as refusal:
        # One line: the reason is a workflow output.
        why = " ".join(str(refusal).split())
        return _with(decided, reason=f"{decided.reason}; {silent}, and {why}")
    return _with(planned, reason=f"{planned.reason}; at {earlier}, because {silent}")


def plan(
    workspace: pathlib.Path,
    config: ReleaseConfig,
    commit: str,
    remote: str,
    releases: GitHubReleases,
) -> Plan:
    observed = observe(workspace, config, commit, remote, releases)
    decided = decide(observed)
    if not decided.is_release_commit:
        return _resume(workspace, remote, releases, observed, decided)
    if decided.work_pending:
        # Release notes come from the dated CHANGELOG section at this commit.
        changelog_section(
            gitops.file_at(workspace, commit, config.changelog), decided.version
        )
    if decided.create_tag:
        return _before_a_silent_head(workspace, remote, releases, observed, decided)
    return decided

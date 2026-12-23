"""``publish`` and ``verify``.

``publish`` re-observes remote state (it never trusts an earlier plan), then
performs only the side effects still pending: the annotated exact tag at the
commit (create-only), the GitHub Release with notes from the dated CHANGELOG
section plus a provenance block, the missing assets and ``SHA256SUMS``, and —
only when declared, only forward, and only once ``verify`` has proven the
Release — the maintained major tag. An asset already published is never
replaced: a build that did not produce its bytes is refused before anything is
added to it.

``verify`` re-downloads every asset, checks each against ``SHA256SUMS`` (the
equivalent of ``sha256sum -c``, plus "no asset is missing and none is
extra"), and proves the exact tag peels to the commit.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
from dataclasses import dataclass

from . import gitops
from .build import BUILD_RECORD, BUILD_RECORD_SCHEMA, SUMS, sha256
from .config import ReleaseConfig, read_release_version
from .errors import ReleaseRefused
from .github import GitHubReleases
from .identity import (
    changelog_section,
    exact_tag_message,
    parse_version,
    release_identity,
)
from .identity_document import NAME as IDENTITY_NAME
from .identity_document import encode as encode_identity
from .identity_document import identity_document
from .identity_document import validate as validate_identity
from .plan import Plan
from .plan import plan as make_plan


#: Heads the block of the notes this engine writes (``release_notes``).
PROVENANCE = "### Provenance"
#: That block as ``release_notes`` writes it, whichever build it names. A person's
#: own text around it, or under the same heading, is not part of it.
_WRITTEN_PROVENANCE = re.compile(
    rf"^{PROVENANCE}\n\n- Repository: .*\n(?:- .*\n)+\n"
    r"```text\n(?:[0-9a-f]{64}  .*\n)+```",
    re.MULTILINE,
)


def parse_sums(text: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        digest, separator, name = line.partition("  ")
        if (
            not separator
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
            or not name
            or "/" in name
            or name in entries
            or name == SUMS
        ):
            raise ReleaseRefused(f"{SUMS} line {number} is malformed: {line!r}")
        entries[name] = digest
    if not entries:
        raise ReleaseRefused(f"{SUMS} names no artifact")
    return entries


@dataclass(frozen=True)
class LocalBuild:
    sums_text: str
    sums: dict[str, str]
    record: dict[str, object]
    files: dict[str, bytes]


def load_build(dist: pathlib.Path, commit: str, version: str) -> LocalBuild:
    try:
        sums_text = (dist / SUMS).read_text(encoding="utf-8")
        record = json.loads((dist / BUILD_RECORD).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReleaseRefused(f"{dist} is not a release build: {error}") from error
    sums = parse_sums(sums_text)
    if (
        not isinstance(record, dict)
        or record.get("schema") != BUILD_RECORD_SCHEMA
        or record.get("commit") != commit
        or record.get("version") != version
    ):
        raise ReleaseRefused(
            f"{dist / BUILD_RECORD} does not record a build of {version} at {commit}"
        )
    files: dict[str, bytes] = {}
    for name, digest in sums.items():
        try:
            data = (dist / name).read_bytes()
        except OSError as error:
            raise ReleaseRefused(f"{name} named by {SUMS} is missing: {error}")
        if sha256(data) != digest:
            raise ReleaseRefused(f"{name} does not match {SUMS}")
        files[name] = data
    extra = sorted(
        path.name
        for path in dist.iterdir()
        if path.is_file() and path.name not in {*sums, SUMS, BUILD_RECORD}
    )
    if extra:
        raise ReleaseRefused(f"{dist} holds files {SUMS} does not name: {extra}")
    return LocalBuild(sums_text=sums_text, sums=sums, record=record, files=files)


def require_test_proof(record: dict[str, object], commit: str) -> None:
    """Refuse a build whose record proves no passing tests at ``commit``.

    Test proof is one of two things (docs/RELEASING.md §4): the build ran the
    ``test`` phase itself (``build`` writes no record unless it passed), or it
    skipped it for a qualified nightly receipt naming this commit. A
    ``verified-upstream`` build carries neither: org CI runs no test phase on
    a pull request, a merge group or a push (AGENTS.md §85).
    """

    phase = record.get("test_phase")
    if record.get("phases") == "run" and isinstance(phase, dict):
        receipt = phase.get("receipt")
        if phase.get("ran") is True:
            return
        if (
            phase.get("ran") is False
            and isinstance(receipt, dict)
            and receipt.get("commit") == commit
        ):
            return
    raise ReleaseRefused(
        f"the build of {commit} carries no test proof: publish needs its own "
        "passing test phase or a qualified nightly receipt for that commit "
        "(build --phases run)"
    )


def phase_provenance(record: dict[str, object]) -> str:
    """How the build proved the target's ``test`` phase, for the notes."""

    phase = record.get("test_phase")
    if not isinstance(phase, dict) or phase.get("ran") is not False:
        return "ran in a clean clone of this commit"
    receipt = phase.get("receipt")
    if not isinstance(receipt, dict):
        return "ran in a clean clone of this commit"
    return (
        f"proven by main's nightly full suite, run {receipt.get('run_id')} "
        f"attempt {receipt.get('run_attempt')} (`{receipt.get('matrix_id')}`), "
        f"verdict `{receipt.get('verdict')}` at commit `{receipt.get('commit')}` "
        f"tree `{receipt.get('tree')}`, receipt sha256 "
        f"`{receipt.get('receipt_sha256')}`"
    )


def release_notes(
    repository: str,
    commit: str,
    version: str,
    date: str,
    changelog_body: str,
    build: LocalBuild,
    config: ReleaseConfig,
) -> str:
    engine = os.environ.get("L9_RELEASE_ENGINE_REVISION", "") or "unrecorded"
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_id = os.environ.get("GITHUB_RUN_ID")
    # The run belongs to the repository that runs the engine (the factory, §4),
    # not to the repository being released.
    runner = os.environ.get("GITHUB_REPOSITORY") or repository
    run = f"{server}/{runner}/actions/runs/{run_id}" if run_id else "not a CI run"
    body = changelog_body.strip() or "_No release notes._"
    return (
        f"{body}\n\n---\n\n{PROVENANCE}\n\n"
        f"- Repository: `{repository}`\n"
        f"- Commit: `{commit}`\n"
        f"- Version: `{version}` from `{config.version_path}` "
        f"(CHANGELOG dated {date})\n"
        f"- Build: `{config.adapter}`, two clean rounds byte-identical, "
        f"`SOURCE_DATE_EPOCH={build.record.get('source_date_epoch')}`\n"
        f"- Test phase: {phase_provenance(build.record)}\n"
        f"- Release engine: `Quantum-L9/l9-ci-core@{engine}`\n"
        f"- Workflow run: {run}\n\n"
        f"```text\n{build.sums_text}```\n"
    )


def publish(
    workspace: pathlib.Path,
    config: ReleaseConfig,
    commit: str,
    dist: pathlib.Path,
    remote: str,
    releases: GitHubReleases,
) -> Plan:
    commit = gitops.resolve_commit(workspace, commit)
    decided = make_plan(workspace, config, commit, remote, releases)
    if decided.commit != commit:
        raise ReleaseRefused(
            f"{decided.exact_tag} is tagged at {decided.commit} and its release is "
            f"unfinished there: build and publish that commit, not {commit}"
        )
    if not decided.is_release_commit or not decided.work_pending:
        print(f"publish: nothing to do — {decided.reason}")
        if decided.is_release_commit:
            verify(workspace, config, commit, remote, releases, dist)
        return decided

    unpublished = decided.create_tag or decided.create_release or decided.upload_assets
    if unpublished:
        _publish_release(workspace, config, commit, dist, remote, releases, decided)
    # The release proves itself before the major tag points anyone at it. When only
    # that tag is missing, the published files decide and nothing is added to them:
    # not this rebuild, nor an identity document an earlier engine did not write.
    verify(
        workspace,
        config,
        commit,
        remote,
        releases,
        dist if unpublished else None,
        require_identity=unpublished,
        check_major=False,
    )
    if decided.advance_major and decided.major_tag:
        gitops.write_major_tag(
            workspace, remote, decided.major_tag, commit, decided.previous_major_sha
        )
        print(f"publish: {decided.major_tag} -> {commit} ({decided.major_verdict})")
    _verify_major(workspace, config, commit, remote, decided.version)
    return decided


def _publish_release(
    workspace: pathlib.Path,
    config: ReleaseConfig,
    commit: str,
    dist: pathlib.Path,
    remote: str,
    releases: GitHubReleases,
    decided: Plan,
) -> None:
    """The exact tag, the GitHub Release and its assets, as far as each is missing."""

    identity = release_identity(decided.version)
    section = changelog_section(
        gitops.file_at(workspace, commit, config.changelog), decided.version
    )
    local = load_build(dist, commit, decided.version)
    require_test_proof(local.record, commit)
    epoch = gitops.commit_epoch(workspace, commit)
    document = encode_identity(
        identity_document(
            releases.repository,
            decided.version,
            identity.exact_tag,
            identity.major_tag,
            commit,
            config.adapter,
            local.sums,
            epoch,
        )
    )

    if decided.create_tag:
        gitops.create_exact_tag(
            workspace,
            remote,
            identity.exact_tag,
            commit,
            exact_tag_message(
                releases.repository, decided.version, section.date, commit
            ),
            epoch=epoch,
        )
        print(f"publish: created {identity.exact_tag} at {commit}")

    # In upload order: SHA256SUMS last, because it marks the assets complete.
    uploads = {
        **{name: local.files[name] for name in sorted(local.files)},
        IDENTITY_NAME: document,
        SUMS: local.sums_text.encode("utf-8"),
    }
    notes = release_notes(
        releases.repository,
        commit,
        decided.version,
        section.date,
        section.body,
        local,
        config,
    )
    release = releases.get_by_tag(identity.exact_tag)
    if release is None:
        release = releases.create(identity.exact_tag, identity.exact_tag, notes)
        print(f"publish: created GitHub Release {identity.exact_tag}")
    present = release.uploaded()
    for name, asset in present.items():
        if releases.download_asset(asset) != uploads.get(name):
            raise ReleaseRefused(
                f"{identity.exact_tag} already carries {name}, and this build of "
                f"{commit} did not produce it. A published asset is never replaced: "
                "release the next version"
            )
    written = _WRITTEN_PROVENANCE.search(release.notes)
    if written and local.sums_text not in written[0]:
        # The run that stopped here had built other bytes and published none of them.
        current = notes[notes.rindex(PROVENANCE) :].rstrip("\n")
        before, after = written.span()
        releases.rewrite_notes(
            release, release.notes[:before] + current + release.notes[after:]
        )
        print(f"publish: rewrote the notes of {identity.exact_tag} for this build")
    for asset in release.assets:
        if not asset.uploaded:
            releases.delete_asset(asset)
            print(f"publish: removed {asset.name}, left empty by a failed upload")
    for name, data in uploads.items():
        if name not in present:
            releases.upload_asset(release, name, data)
            print(f"publish: uploaded {name}")


def verify(
    workspace: pathlib.Path,
    config: ReleaseConfig,
    commit: str,
    remote: str,
    releases: GitHubReleases,
    dist: pathlib.Path | None = None,
    require_identity: bool = False,
    check_major: bool = True,
) -> None:
    commit = gitops.resolve_commit(workspace, commit)
    version = read_release_version(workspace, config, commit)
    identity = release_identity(version)
    tags = gitops.remote_tags(workspace, remote)
    target = tags.get(identity.exact_tag)
    if target != commit:
        raise ReleaseRefused(
            f"{identity.exact_tag} points at {target or 'nothing'}, not {commit}"
        )
    release = releases.get_by_tag(identity.exact_tag)
    if release is None:
        raise ReleaseRefused(f"no GitHub Release for {identity.exact_tag}")
    assets = release.uploaded()
    if SUMS not in assets:
        raise ReleaseRefused(f"release {identity.exact_tag} has no {SUMS} asset")
    sums_bytes = releases.download_asset(assets[SUMS])
    try:
        sums_text = sums_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ReleaseRefused(f"published {SUMS} is not UTF-8") from error
    sums = parse_sums(sums_text)
    if dist is not None and (dist / SUMS).is_file():
        if (dist / SUMS).read_text(encoding="utf-8") != sums_text:
            raise ReleaseRefused(f"published {SUMS} differs from the local build")
    extra = sorted(set(assets) - set(sums) - {SUMS, IDENTITY_NAME})
    missing = sorted(set(sums) - set(assets))
    if missing or extra:
        raise ReleaseRefused(
            f"release assets disagree with {SUMS}: missing {missing}, extra {extra}"
        )
    if IDENTITY_NAME in assets:
        try:
            document = json.loads(
                releases.download_asset(assets[IDENTITY_NAME]).decode("utf-8")
            )
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ReleaseRefused(f"published {IDENTITY_NAME} is not JSON: {error}")
        validate_identity(
            document,
            repository=releases.repository,
            tag=identity.exact_tag,
            version=version,
            commit=commit,
            channel=identity.major_tag,
            sums=sums,
        )
        print(f"{IDENTITY_NAME}: OK")
    elif require_identity:
        raise ReleaseRefused(
            f"release {identity.exact_tag} has no {IDENTITY_NAME}; a release "
            "published by this engine always carries its identity document"
        )
    for name, digest in sorted(sums.items()):
        actual = sha256(releases.download_asset(assets[name]))
        if actual != digest:
            raise ReleaseRefused(
                f"{name}: FAILED (published {actual}, expected {digest})"
            )
        print(f"{name}: OK")
    if check_major:
        _verify_major(workspace, config, commit, remote, version)
    print(f"verify: {identity.exact_tag} -> {commit}; {len(sums)} asset(s) verified")


def _verify_major(
    workspace: pathlib.Path,
    config: ReleaseConfig,
    commit: str,
    remote: str,
    version: str,
) -> None:
    """A declared major tag exists and is not behind ``version``."""

    if not config.major_tag:
        return
    identity = release_identity(version)
    major = gitops.remote_tags(workspace, remote).get(identity.major_tag)
    if major is None:
        raise ReleaseRefused(f"declared major tag {identity.major_tag} is absent")
    if major != commit:
        gitops.fetch_commit(workspace, remote, major)
        # Refuses (absent_at_ref) when the major predates version_path.
        at_major = read_release_version(workspace, config, major)
        if parse_version(at_major) < identity.key:
            raise ReleaseRefused(
                f"{identity.major_tag} is at {at_major}, behind {version}"
            )

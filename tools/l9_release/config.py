"""``.l9/release.json`` — the ``l9.release/v1`` repository release declaration.

A repository describes *what* it releases; Core decides *how*. The document is
closed: every field is required and an unknown field fails closed, exactly
like ``.l9/ci.json``. It carries no credentials, no workflow, no tool
versions, no commands, and no Core revision.

.. code-block:: json

    {
      "schema": "l9.release/v1",
      "adapter": "python-uv",
      "version_authority": "pyproject.toml",
      "changelog": "CHANGELOG.md",
      "major_tag": false
    }

``adapter`` selects the Core build adapter. ``version_authority`` is a
consistency assertion: it must name the one file that adapter reads the
version from (``pyproject.toml`` ``[project].version`` for ``python-uv``,
``package.json`` ``version`` for ``node-npm``), so a repository cannot point
the engine at a second version source.

Nested package layout (founder decision D1, the ``package_dir`` freeze
exception): ``version_authority`` may instead be a contained
repository-relative path whose final component is that same file, for example
``"constellation-gate/pyproject.toml"``. It is still the one version
authority: ``ReleaseConfig.version_path`` is that path, ``package_dir`` is its
directory, the adapter builds from ``package_dir``, and every version read goes
through :func:`read_release_version`. The bare file name is the root layout and
behaves exactly as before. A path that escapes the repository (absolute, ``..``,
``.``, an empty component, a backslash, or a symlink at the ref) is refused
with a typed :class:`VersionPathRefused`. ``changelog`` is a repository-relative
path. ``major_tag`` opts into advancing the maintained ``vMAJOR`` tag, forward
only. ``release.schema.json`` beside this module is the published JSON Schema
of the same contract; ``tests/release_engine`` proves the two agree.
"""

from __future__ import annotations

import json
import pathlib
from dataclasses import dataclass
from typing import Any

from . import gitops
from .errors import ReleaseRefused
from .identity import read_version

SCHEMA = "l9.release/v1"
CONFIG_PATH = pathlib.PurePosixPath(".l9/release.json")
SCHEMA_PATH = pathlib.Path(__file__).with_name("release.schema.json")

#: adapter -> the only file it reads the version from.
ADAPTER_VERSION_AUTHORITY = {
    "python-uv": "pyproject.toml",
    "node-npm": "package.json",
}
FIELDS = ("schema", "adapter", "version_authority", "changelog", "major_tag")

#: Optional fields. ``package_digest_path`` names the package source tree whose
#: digest the release attests (``build.package_tree``): the identity document
#: then carries ``package_digest`` and SHA256SUMS a matching ``.package-tree``
#: asset line. Absent, the release is byte-identical to one without it.
OPTIONAL_FIELDS = ("package_digest_path",)

#: Core releases itself through docs/release/tag-and-release.sh, the single
#: authorized writer of Core's exact namespace (.l9/release-plane.yaml
#: release_writers). The engine must never become a second writer there.
REFUSED_REPOSITORIES = frozenset({"quantum-l9/l9-ci-core"})


#: Files a build tool discovers by walking up from the directory it runs in.
#: In a nested layout any of them in a strict ancestor directory inside the
#: repository would leak into the package's build, so the engine refuses.
#: uv searches "the current directory, or ... the nearest parent directory" for
#: uv.toml / pyproject.toml (a pyproject.toml without [tool.uv] is skipped and
#: the search continues), walks every ancestor for [tool.uv.workspace], and
#: reads .python-version from parents. npm walks up to an ancestor
#: package.json whose workspaces include the package and loads that prefix's
#: .npmrc as project configuration.
ANCESTOR_CONFIG_FILES = {
    "python-uv": ("pyproject.toml", "uv.toml", ".python-version"),
    "node-npm": ("package.json", ".npmrc"),
}

ROOT_PACKAGE_DIR = "."


class VersionPathRefused(ReleaseRefused):
    """The version authority path is not admissible. ``reason`` is typed:

    ``not_contained``   the declared path is not a contained repository path;
    ``symlink``         a component of the path is a symlink at the ref;
    ``absent_at_ref``   the path does not exist at the ref being read (for
                        example a prior major tag cut before the layout);
    ``not_a_file``      the path names a tree, not a file, at the ref;
    ``ancestor_config`` a build-tool config file in an ancestor directory
                        would leak into a nested build.
    """

    REASONS = frozenset(
        {"not_contained", "symlink", "absent_at_ref", "not_a_file", "ancestor_config"}
    )

    def __init__(self, reason: str, message: str) -> None:
        if reason not in self.REASONS:
            raise ValueError(f"unknown VersionPathRefused reason {reason!r}")
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class ReleaseConfig:
    adapter: str
    version_authority: str
    changelog: str
    major_tag: bool
    package_digest_path: str | None = None

    @property
    def version_path(self) -> str:
        """Repository-relative path of the single version authority."""

        return self.version_authority

    @property
    def version_file(self) -> str:
        """The adapter's version file name (the format ``read_version`` parses)."""

        return pathlib.PurePosixPath(self.version_authority).name

    @property
    def package_dir(self) -> str:
        """Directory the adapter builds from; ``"."`` for the root layout."""

        return str(pathlib.PurePosixPath(self.version_authority).parent)


def _relative_path(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ReleaseRefused(f"{CONFIG_PATH}: {field} must be a non-empty string")
    path = pathlib.PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "\\" in value:
        raise ReleaseRefused(
            f"{CONFIG_PATH}: {field} must be a repository-relative path: {value!r}"
        )
    return str(path)


def _contained_path(value: object, field: str) -> str:
    """A contained, normalised posix path: no absolute, '.', '..', empty part."""

    if not isinstance(value, str) or not value:
        raise ReleaseRefused(f"{CONFIG_PATH}: {field} must be a non-empty string")
    parts = value.split("/")
    if (
        "\\" in value
        or pathlib.PurePosixPath(value).is_absolute()
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise ReleaseRefused(
            f"{CONFIG_PATH}: {field} must be a contained repository-relative "
            f"path: {value!r}"
        )
    return value


def _version_path(value: object) -> str:
    """Admit ``version_authority`` only as a contained, normalised posix path."""

    if not isinstance(value, str) or not value:
        raise VersionPathRefused(
            "not_contained",
            f"{CONFIG_PATH}: version_authority must be a non-empty string",
        )
    path = pathlib.PurePosixPath(value)
    parts = value.split("/")
    if (
        "\\" in value
        or path.is_absolute()
        or any(part in ("", ".", "..") for part in parts)
        or str(path) != value
    ):
        raise VersionPathRefused(
            "not_contained",
            f"{CONFIG_PATH}: version_authority must be a contained "
            f"repository-relative path: {value!r}",
        )
    return value


def parse_config(document: Any) -> ReleaseConfig:
    """Validate an ``l9.release/v1`` document; fail closed on anything else."""

    if not isinstance(document, dict):
        raise ReleaseRefused(f"{CONFIG_PATH} must be a JSON object")
    unknown = sorted(set(document) - set(FIELDS) - set(OPTIONAL_FIELDS))
    if unknown:
        raise ReleaseRefused(f"{CONFIG_PATH}: unknown field(s): {', '.join(unknown)}")
    missing = [field for field in FIELDS if field not in document]
    if missing:
        raise ReleaseRefused(f"{CONFIG_PATH}: missing field(s): {', '.join(missing)}")
    if document["schema"] != SCHEMA:
        raise ReleaseRefused(
            f"{CONFIG_PATH}: schema must be {SCHEMA!r}, got {document['schema']!r}"
        )
    adapter = document["adapter"]
    if not isinstance(adapter, str) or adapter not in ADAPTER_VERSION_AUTHORITY:
        raise ReleaseRefused(
            f"{CONFIG_PATH}: adapter must be one of "
            f"{sorted(ADAPTER_VERSION_AUTHORITY)}, got {adapter!r}"
        )
    authority = _version_path(document["version_authority"])
    if pathlib.PurePosixPath(authority).name != ADAPTER_VERSION_AUTHORITY[adapter]:
        raise ReleaseRefused(
            f"{CONFIG_PATH}: adapter {adapter!r} reads its version from "
            f"{ADAPTER_VERSION_AUTHORITY[adapter]!r}; version_authority is "
            f"{authority!r}"
        )
    major_tag = document["major_tag"]
    if not isinstance(major_tag, bool):
        raise ReleaseRefused(f"{CONFIG_PATH}: major_tag must be a boolean")
    package_digest_path = None
    if "package_digest_path" in document:
        package_digest_path = _contained_path(
            document["package_digest_path"], "package_digest_path"
        )
    return ReleaseConfig(
        adapter=adapter,
        version_authority=authority,
        changelog=_relative_path(document["changelog"], "changelog"),
        major_tag=major_tag,
        package_digest_path=package_digest_path,
    )


def load_config(workspace: pathlib.Path) -> ReleaseConfig | None:
    """Return the declaration, or ``None`` when the repository has none.

    The repository factory calls this too, on a tree that has no commit yet.
    """

    path = workspace / CONFIG_PATH
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReleaseRefused(f"{CONFIG_PATH} is not readable JSON: {error}") from error
    return parse_config(document)


def config_at(workspace: pathlib.Path, commit: str) -> ReleaseConfig:
    """The declaration ``commit`` carries: what a release resumed there follows."""

    try:
        document = json.loads(gitops.file_at(workspace, commit, str(CONFIG_PATH)))
    except json.JSONDecodeError as error:
        raise ReleaseRefused(
            f"{CONFIG_PATH} at {commit} is not readable JSON: {error}"
        ) from error
    return parse_config(document)


def _tree_entry(workspace: pathlib.Path, ref: str, path: str) -> tuple[str, str] | None:
    """``(mode, type)`` of ``path`` at ``ref``, or ``None`` when absent."""

    listing = gitops.git(workspace, "ls-tree", "-z", ref, "--", path).stdout
    for record in listing.split("\0"):
        meta, _, name = record.partition("\t")
        if name == path:
            mode, kind, _ = meta.split(" ", 2)
            return mode, kind
    return None


def _contained_file_at(workspace: pathlib.Path, ref: str, path: str) -> None:
    """Refuse unless every component of ``path`` at ``ref`` is a real tree or
    file inside the repository: no symlink anywhere on the way."""

    parts = pathlib.PurePosixPath(path).parts
    for depth in range(1, len(parts) + 1):
        prefix = "/".join(parts[:depth])
        entry = _tree_entry(workspace, ref, prefix)
        if entry is None:
            raise VersionPathRefused("absent_at_ref", f"{path} does not exist at {ref}")
        mode, kind = entry
        if mode == "120000":
            raise VersionPathRefused(
                "symlink",
                f"{path} is not contained at {ref}: {prefix} is a symlink",
            )
        if depth < len(parts) and kind != "tree":
            raise VersionPathRefused("absent_at_ref", f"{path} does not exist at {ref}")
        if depth == len(parts) and kind != "blob":
            raise VersionPathRefused("not_a_file", f"{path} is not a file at {ref}")


def read_release_version(
    workspace: pathlib.Path, config: ReleaseConfig, ref: str
) -> str:
    """The one way the engine reads a release version, at any ref.

    Every read site (build, plan, publish, verify, and the prior-major reads)
    calls this, so there is exactly one version authority and one read path.
    A ref that lacks ``version_path`` (a prior major cut before a nested
    layout existed) is refused with reason ``absent_at_ref``; it never falls
    back to the root file or any other path.
    """

    _contained_file_at(workspace, ref, config.version_path)
    return read_version(
        config.version_file, gitops.file_at(workspace, ref, config.version_path)
    )


def refuse_leaking_ancestor_config(
    workspace: pathlib.Path, config: ReleaseConfig, ref: str
) -> None:
    """Nested layout only: refuse when a build-tool configuration file sits in
    any strict ancestor directory of ``package_dir`` inside the repository at
    ``ref``. The root layout has no ancestor inside the repository."""

    if config.package_dir == ROOT_PACKAGE_DIR:
        return
    directory = pathlib.PurePosixPath(config.package_dir)
    for ancestor in reversed(directory.parents):
        for name in ANCESTOR_CONFIG_FILES[config.adapter]:
            candidate = (ancestor / name).as_posix()
            if _tree_entry(workspace, ref, candidate) is not None:
                raise VersionPathRefused(
                    "ancestor_config",
                    f"{candidate} at {ref} would be discovered by the "
                    f"{config.adapter} build of {config.package_dir}; a nested "
                    "package builds only from its own configuration",
                )


def refuse_core_repository(repository: str | None) -> None:
    if repository and repository.lower() in REFUSED_REPOSITORIES:
        raise ReleaseRefused(
            f"{repository} releases only through docs/release/tag-and-release.sh "
            "(.l9/release-plane.yaml release_writers); the engine refuses it"
        )

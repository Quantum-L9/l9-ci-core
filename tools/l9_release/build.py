"""``build``: reproducible release artifacts from a clean exact commit.

Each build round clones the exact commit into a fresh directory and runs the
adapter with ``SOURCE_DATE_EPOCH`` set to the commit time. Two rounds must be
byte-identical or the build fails: reproducibility is proven, not assumed.

Adapters:

``python-uv``  ``uv build --sdist --wheel``. setuptools ignores
               ``SOURCE_DATE_EPOCH`` for sdist members (tar member mtimes and the
               gzip header differ per build), so only the sdist archive
               *envelope* is normalised: members sorted, ``mtime`` = epoch,
               uid/gid 0, empty uname/gname, PAX headers dropped, gzip mtime 0
               and no filename. Every member's name, type, mode, link target and
               content digest is proven unchanged by the normalisation.
               Wheels are not touched.
``node-npm``   ``npm pack --ignore-scripts``. The package's published content
               must be committed; lifecycle scripts do not run at release.

The make-v1 phases (``setup validate check test``) are a precondition.
``--phases run`` executes them in a separate clean clone of the exact commit
first, one Make invocation per phase, in order, stopping at the first failure; Core's release runner always uses it, because org CI never evaluates a
consumer's default-branch commit. ``--phases verified-upstream`` runs none of
them and builds the artifacts only, for a local look: ``publish`` refuses such
a build, because it carries no test proof. There is no default.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import pathlib
import subprocess
import tarfile
import time
from dataclasses import dataclass

from . import gitops, suite_receipt
from .config import (
    ROOT_PACKAGE_DIR,
    ReleaseConfig,
    VersionPathRefused,
    read_release_version,
    refuse_leaking_ancestor_config,
)
from .errors import ReleaseInfrastructureError, ReleaseRefused
from .identity import release_identity
from .identity_document import PACKAGE_TREE_SUFFIX

SUMS = "SHA256SUMS"
BUILD_RECORD = "build-record.json"
BUILD_RECORD_SCHEMA = "l9.release-build/v1"
PHASES = ("setup", "validate", "check", "test")
PHASE_MODES = ("verified-upstream", "run")
#: The phases a qualified receipt of main's own CI may prove for the exact
#: commit and tree (``suite_receipt``). Only the test suite: ``setup``,
#: ``validate`` and ``check`` always run.
REUSABLE_PHASES = frozenset({"test"})


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# sdist envelope normalisation
# ---------------------------------------------------------------------------

Member = tuple[str, bytes, int, str, str | None, int]


def _members(archive: tarfile.TarFile) -> dict[str, Member]:
    members: dict[str, Member] = {}
    for info in archive.getmembers():
        digest: str | None = None
        if info.isfile():
            stream = archive.extractfile(info)
            if stream is None:
                raise ReleaseInfrastructureError(f"unreadable sdist member {info.name}")
            digest = sha256(stream.read())
        if info.name in members:
            raise ReleaseRefused(f"sdist has a duplicate member {info.name!r}")
        members[info.name] = (
            info.name,
            info.type,
            info.mode,
            info.linkname,
            digest,
            info.size,
        )
    return members


def normalise_sdist(data: bytes, epoch: int) -> bytes:
    """Return the sdist with a deterministic envelope and identical members."""

    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as source:
            before = _members(source)
            entries: list[tuple[tarfile.TarInfo, bytes | None]] = []
            for info in sorted(source.getmembers(), key=lambda item: item.name):
                content: bytes | None = None
                if info.isfile():
                    stream = source.extractfile(info)
                    if stream is None:
                        raise ReleaseInfrastructureError(f"unreadable {info.name}")
                    content = stream.read()
                clean = tarfile.TarInfo(info.name)
                clean.type = info.type
                clean.mode = info.mode
                clean.linkname = info.linkname
                clean.size = len(content) if content is not None else 0
                clean.mtime = epoch
                clean.uid = clean.gid = 0
                clean.uname = clean.gname = ""
                clean.devmajor, clean.devminor = info.devmajor, info.devminor
                entries.append((clean, content))
    except (tarfile.TarError, OSError, EOFError) as error:
        raise ReleaseRefused(f"sdist is not a readable .tar.gz: {error}") from error

    tar_bytes = io.BytesIO()
    with tarfile.open(fileobj=tar_bytes, mode="w", format=tarfile.PAX_FORMAT) as target:
        for clean, content in entries:
            target.addfile(clean, io.BytesIO(content) if content is not None else None)
    compressed = io.BytesIO()
    with gzip.GzipFile(
        filename="", mode="wb", fileobj=compressed, mtime=0, compresslevel=9
    ) as gz:
        gz.write(tar_bytes.getvalue())
    result = compressed.getvalue()

    with tarfile.open(fileobj=io.BytesIO(result), mode="r:gz") as check:
        after = _members(check)
    if before != after:
        changed = sorted(
            name
            for name in set(before) | set(after)
            if before.get(name) != after.get(name)
        )
        raise ReleaseInfrastructureError(
            "sdist normalisation changed member identity: " + ", ".join(changed)
        )
    return result


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------


def adapter_command(adapter: str, out_dir: pathlib.Path) -> list[str]:
    if adapter == "python-uv":
        return ["uv", "build", "--sdist", "--wheel", "--out-dir", str(out_dir)]
    if adapter == "node-npm":
        return ["npm", "pack", "--ignore-scripts", "--pack-destination", str(out_dir)]
    raise ReleaseRefused(f"unsupported adapter {adapter!r}")


def _environment(epoch: int) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "SOURCE_DATE_EPOCH": str(epoch),
            "TZ": "UTC",
            "LC_ALL": "C.UTF-8",
            "PYTHONHASHSEED": "0",
            "UV_NO_PROGRESS": "1",
            "npm_config_update_notifier": "false",
            "npm_config_fund": "false",
            "npm_config_audit": "false",
        }
    )
    return env


def _run(command: list[str], cwd: pathlib.Path, env: dict[str, str], what: str) -> None:
    try:
        completed = subprocess.run(
            command, cwd=cwd, env=env, text=True, capture_output=True, check=False
        )
    except OSError as error:
        raise ReleaseInfrastructureError(f"{what}: cannot run {command[0]}: {error}")
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout).strip()[-2000:]
        raise ReleaseRefused(f"{what} failed ({completed.returncode}): {tail}")


#: Files a build tool writes into its output directory that are not artifacts:
#: ``uv build`` drops a ``.gitignore`` (``*``) into ``--out-dir``.
TOOL_DROPPINGS = {"python-uv": frozenset({".gitignore"}), "node-npm": frozenset()}


def _collect(adapter: str, out_dir: pathlib.Path) -> dict[str, bytes]:
    files = {
        path.name: path.read_bytes()
        for path in sorted(out_dir.iterdir())
        if path.is_file() and path.name not in TOOL_DROPPINGS[adapter]
    }
    names = set(files)
    if adapter == "python-uv":
        sdists = [name for name in names if name.endswith(".tar.gz")]
        wheels = [name for name in names if name.endswith(".whl")]
        if len(sdists) != 1 or not wheels or len(names) != len(sdists) + len(wheels):
            raise ReleaseRefused(
                f"python-uv must produce one sdist and at least one wheel: {sorted(names)}"
            )
    else:
        if len(names) != 1 or not next(iter(names)).endswith(".tgz"):
            raise ReleaseRefused(f"node-npm must produce one .tgz: {sorted(names)}")
    return files


def build_round(
    workspace: pathlib.Path,
    adapter: str,
    commit: str,
    epoch: int,
    scratch: pathlib.Path,
    package_dir: str = ROOT_PACKAGE_DIR,
) -> dict[str, bytes]:
    source = scratch / "src"
    out_dir = scratch / "out"
    gitops.clean_clone(workspace, source, commit)
    out_dir.mkdir(parents=True)
    build_dir = source
    if package_dir != ROOT_PACKAGE_DIR:
        # The version read already proved every component is a real tree at
        # the commit; this re-proves containment on the materialised clone.
        build_dir = (source / package_dir).resolve()
        if not build_dir.is_dir() or not build_dir.is_relative_to(source.resolve()):
            raise VersionPathRefused(
                "not_contained",
                f"package directory {package_dir} is not inside the clone",
            )
    _run(
        adapter_command(adapter, out_dir),
        build_dir,
        _environment(epoch),
        f"{adapter} build",
    )
    files = _collect(adapter, out_dir)
    if adapter == "python-uv":
        files = {
            name: normalise_sdist(data, epoch) if name.endswith(".tar.gz") else data
            for name, data in files.items()
        }
    return files


def run_phases(
    workspace: pathlib.Path,
    commit: str,
    epoch: int,
    scratch: pathlib.Path,
    skip: frozenset[str] = frozenset(),
) -> None:
    """Run each make-v1 phase as its own Make invocation, in order, fail-fast.

    One clean clone of the exact commit serves every phase, so what ``setup``
    establishes (a ``.venv``, installed tools) is what the later phases use.
    The phases are separate invocations, never ``make setup validate check
    test``: the make-v1/make-v2 ABI is one invocation per phase, which is how
    org CI runs it, and Make reads a Makefile once per invocation. A consumer
    Repo.mk that resolves ``PYTHON :=`` at parse time would otherwise pick the
    system interpreter before ``setup`` created the venv, and every later
    phase would run under it. The first failing phase refuses the build;
    later phases do not run. ``test`` is the full suite in both facades
    (make-v2's ``test-fast`` is the pull-request selection, never a release
    gate). ``skip`` names phases already proven for this exact commit and
    tree (only ``test``, by :func:`prove_test_phase`); every other phase
    runs.
    """

    if not skip <= REUSABLE_PHASES:
        raise ReleaseRefused(f"only {sorted(REUSABLE_PHASES)} may be skipped")
    source = scratch / "phases"
    gitops.clean_clone(workspace, source, commit)
    environment = _environment(epoch)
    for phase in PHASES:
        if phase in skip:
            progress(f"make-v1 phase {phase}: proven by a qualified receipt; not run")
            continue
        progress(f"make-v1 phase {phase}: started")
        started = time.monotonic()
        try:
            _run(["make", phase], source, environment, f"make-v1 phase {phase}")
        finally:
            # Printed whether the phase passed or failed, so a job cancelled
            # at its time limit still shows how long each phase took.
            progress(
                f"make-v1 phase {phase}: ended after {time.monotonic() - started:.0f}s"
            )


def progress(line: str) -> None:
    """A release progress line, written through at once.

    stdout is a pipe on a runner, so Python buffers it; a job cancelled at its
    time limit loses whatever was still buffered (run 50926563106 showed no
    build line at all). Progress is flushed as it is printed.
    """

    print(line, flush=True)


def prove_test_phase(
    workspace: pathlib.Path,
    repository: str | None,
    commit: str,
    path: pathlib.Path | None,
) -> dict[str, object]:
    """What proves the ``test`` phase: a qualified receipt, or running it.

    ``path`` is the record ``suite_receipt.qualify`` wrote. It lets the build
    skip ``test`` only when it is a qualified record of this schema naming
    this repository, this exact commit and the tree this checkout computes
    for it. Anything else, an absent or unreadable file included, means the
    phase runs; the reason is recorded either way.
    """

    ran: dict[str, object] = {"ran": True, "receipt": None}
    if path is None:
        return {**ran, "reason": "no test receipt was offered"}
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return {**ran, "reason": f"the test receipt record is unreadable: {error}"}
    if not isinstance(record, dict) or record.get("schema") != suite_receipt.SCHEMA:
        return {
            **ran,
            "reason": f"the test receipt record is not {suite_receipt.SCHEMA}",
        }
    if record.get("qualified") is not True:
        return {
            **ran,
            "reason": f"not qualified: {record.get('reason') or 'no reason'}",
        }
    tree = suite_receipt.tree_of(workspace, commit)
    receipt = record.get("receipt")
    for field, recorded, actual in (
        ("repository", record.get("repository"), repository),
        ("commit", record.get("commit"), commit),
        ("tree", record.get("tree"), tree),
        ("receipt commit", (receipt or {}).get("commit"), commit),
        ("receipt tree", (receipt or {}).get("tree"), tree),
    ):
        if not isinstance(receipt, dict) or actual is None or recorded != actual:
            return {
                **ran,
                "reason": f"the test receipt {field} {recorded!r} is not {actual!r}",
            }
    return {"ran": False, "receipt": receipt, "reason": record.get("reason")}


def sums_text(files: dict[str, bytes]) -> str:
    return "".join(f"{sha256(files[name])}  {name}\n" for name in sorted(files))


def _package_noise(path: str) -> bool:
    return "__pycache__" in path.split("/") or path.endswith(".pyc")


def package_tree(workspace: pathlib.Path, commit: str, path: str) -> bytes:
    """The package-tree asset: the bytes whose sha256 is the package digest.

    One line ``<path>\\0<sha256 hex>\\0<bytes>\\n`` per regular file under
    ``path`` at ``commit`` (what ``git archive`` would hold), path relative to
    ``path``, ``__pycache__`` and ``*.pyc`` excluded, lines in UTF-8 byte order
    of the path (L8-PKGDIGEST option (a)). Its sha256 is the package digest a
    consumer recomputes over the installed package. A symlink or submodule in
    the tree has no single content to attest and is refused, as is a path that
    is not a non-empty directory at the commit.
    """
    listing = subprocess.run(
        ["git", "-C", str(workspace), "ls-tree", "-r", "-z", commit, "--", f"{path}/"],
        capture_output=True,
        check=False,
    )
    if listing.returncode != 0:
        raise ReleaseInfrastructureError(
            f"git ls-tree {commit} {path} failed: {listing.stderr.decode(errors='replace')}"
        )
    lines: list[tuple[bytes, bytes]] = []
    prefix = f"{path}/"
    for record in listing.stdout.split(b"\0"):
        if not record:
            continue
        meta, _, raw_name = record.partition(b"\t")
        mode, kind, oid = meta.decode("ascii").split(" ")
        name = raw_name.decode("utf-8")
        if not name.startswith(prefix):
            raise ReleaseRefused(f"package_digest_path {path}: unexpected entry {name}")
        relative = name[len(prefix) :]
        if _package_noise(relative):
            continue
        if kind != "blob" or mode not in ("100644", "100755"):
            raise ReleaseRefused(
                f"package_digest_path {path}: {relative} is a {kind} (mode {mode}), "
                "not a regular file; a package tree must hold regular files only"
            )
        content = subprocess.run(
            ["git", "-C", str(workspace), "cat-file", "blob", oid],
            capture_output=True,
            check=False,
        )
        if content.returncode != 0:
            raise ReleaseInfrastructureError(f"git cat-file blob {oid} failed")
        encoded = relative.encode("utf-8")
        lines.append(
            (
                encoded,
                encoded
                + b"\0"
                + sha256(content.stdout).encode("ascii")
                + b"\0"
                + str(len(content.stdout)).encode("ascii")
                + b"\n",
            )
        )
    if not lines:
        raise ReleaseRefused(
            f"package_digest_path {path} holds no regular file at {commit}"
        )
    return b"".join(line for _, line in sorted(lines))


def package_tree_name(path: str, version: str) -> str:
    return f"{pathlib.PurePosixPath(path).name}-{version}{PACKAGE_TREE_SUFFIX}"


def _require_reproducible(first: dict[str, bytes], second: dict[str, bytes]) -> None:
    """Refuse unless two build rounds produced byte-identical files."""

    if first == second:
        return
    lines = [
        f"  {name}: {sha256(first[name]) if name in first else '-'} vs "
        f"{sha256(second[name]) if name in second else '-'}"
        for name in sorted(set(first) | set(second))
    ]
    raise ReleaseRefused("build is not reproducible:\n" + "\n".join(lines))


def _run_proven_phases(
    workspace: pathlib.Path,
    repository: str | None,
    commit: str,
    epoch: int,
    scratch: pathlib.Path,
    test_receipt: pathlib.Path | None,
) -> dict[str, object]:
    """Run the make-v1 phases, skipping ``test`` only when a qualified
    receipt proves it (:func:`prove_test_phase`); return that evidence."""

    test_phase = prove_test_phase(workspace, repository, commit, test_receipt)
    progress(f"make-v1 phase test: {test_phase['reason']}")
    skip = frozenset() if test_phase["ran"] else frozenset({"test"})
    run_phases(workspace, commit, epoch, scratch, skip)
    return test_phase


@dataclass(frozen=True)
class BuildResult:
    version: str
    commit: str
    epoch: int
    artifacts: dict[str, str]


def build(
    workspace: pathlib.Path,
    config: ReleaseConfig,
    commit: str,
    out_dir: pathlib.Path,
    scratch: pathlib.Path,
    phases: str,
    test_receipt: pathlib.Path | None = None,
    repository: str | None = None,
) -> BuildResult:
    if phases not in PHASE_MODES:
        raise ReleaseRefused(f"--phases must be one of {PHASE_MODES}")
    if test_receipt is not None and phases != "run":
        raise ReleaseRefused("--test-receipt applies to --phases run only")
    gitops.require_clean(workspace)
    commit = gitops.resolve_commit(workspace, commit)
    epoch = gitops.commit_epoch(workspace, commit)
    version = read_release_version(workspace, config, commit)
    release_identity(version)
    refuse_leaking_ancestor_config(workspace, config, commit)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ReleaseRefused(f"output directory {out_dir} is not empty")
    scratch.mkdir(parents=True, exist_ok=True)
    test_phase: dict[str, object] | None = None
    if phases == "run":
        test_phase = _run_proven_phases(
            workspace, repository, commit, epoch, scratch, test_receipt
        )

    first = build_round(
        workspace,
        config.adapter,
        commit,
        epoch,
        scratch / "round-1",
        config.package_dir,
    )
    second = build_round(
        workspace,
        config.adapter,
        commit,
        epoch,
        scratch / "round-2",
        config.package_dir,
    )
    _require_reproducible(first, second)

    if config.package_digest_path is not None:
        # The package digest is attested as one more asset, named in SHA256SUMS
        # like every other, so publish uploads it and verify checks it.
        tree = package_tree(workspace, commit, config.package_digest_path)
        name = package_tree_name(config.package_digest_path, version)
        if name in first:
            raise ReleaseRefused(f"the build already produced an asset named {name}")
        first = {**first, name: tree}
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, data in first.items():
        (out_dir / name).write_bytes(data)
    (out_dir / SUMS).write_text(sums_text(first), encoding="utf-8")
    artifacts = {name: sha256(data) for name, data in sorted(first.items())}
    record = {
        "schema": BUILD_RECORD_SCHEMA,
        "adapter": config.adapter,
        "version": version,
        "commit": commit,
        "source_date_epoch": epoch,
        "rounds": 2,
        "phases": phases,
        "artifacts": artifacts,
    }
    if test_phase is not None:
        # How the test phase was proven: ran here, or the exact receipt of
        # main's own CI it relied on (run, attempt, commit, tree, verdict and
        # the receipt's sha256).
        record["test_phase"] = test_phase
    # The record is not an asset: publish uploads only the files SHA256SUMS
    # names, plus SHA256SUMS itself, and reads the record for provenance.
    (out_dir / BUILD_RECORD).write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return BuildResult(version=version, commit=commit, epoch=epoch, artifacts=artifacts)

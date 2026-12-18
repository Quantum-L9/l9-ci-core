"""Check out a caller-chosen revision only once it is proven trusted.

CORE-SAFECHECKOUT. A workflow that checks out a revision a caller, an input or
an event names runs that revision's code with the job's token. A 40-hex check
alone admits a fork or ``refs/pull/*`` head, so the revision is untrusted until
one of these holds:

* ``run-commit``: the repository is this run's own (``GITHUB_REPOSITORY``) and
  the revision is ``GITHUB_SHA``. That code already loaded this workflow, so it
  gains nothing by being checked out (a pull request's own proof passes it).
  ``allow-run-commit: false`` turns this rule off.
* ``default-branch``: ``GET repos/{repo}/compare/{default}...{sha}`` reports
  ``identical`` or ``behind``. The revision is then the default branch's head
  or one of its ancestors: it went through the branch's protection.
* ``tag``: the ref is a tag name that matches an ``admitted-tags`` pattern, and
  it resolves (annotated tags followed) to the commit that is checked out.

Anything else fails closed before git fetches anything: a short or uppercase
SHA, a branch name, ``refs/...``, ``ahead`` or ``diverged``, an empty status,
an API error. The proven SHA, never the input, is what git fetches, and the
checked-out ``HEAD`` must equal it.

The token is removed from the process environment first. It reaches the API as
an ``Authorization`` header and git only as a per-command
``http.https://github.com/.extraheader``, never argv, a remote URL or a later
step (checkout-external's pattern).
"""

from __future__ import annotations

import base64
import fnmatch
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

TOKEN_ENV = "L9_TRUSTED_CHECKOUT_TOKEN"
REPOSITORY_ENV = "L9_TRUSTED_CHECKOUT_REPOSITORY"
REF_ENV = "L9_TRUSTED_CHECKOUT_REF"
PATH_ENV = "L9_TRUSTED_CHECKOUT_PATH"
ADMITTED_TAGS_ENV = "L9_TRUSTED_CHECKOUT_ADMITTED_TAGS"
ALLOW_RUN_COMMIT_ENV = "L9_TRUSTED_CHECKOUT_ALLOW_RUN_COMMIT"
FETCH_DEPTH_ENV = "L9_TRUSTED_CHECKOUT_FETCH_DEPTH"

REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA = re.compile(r"^[0-9a-f]{40}$")
# A tag name as the caller passes it: no refs/ prefix, no leading dash, no
# "..", no characters git refuses in a ref name.
TAG = re.compile(
    r"^(?!-)(?!refs/)(?!.*\.\.)(?!.*//)[A-Za-z0-9][A-Za-z0-9._/+-]{0,199}$"
)
PATH_PART = re.compile(r"^[A-Za-z0-9_.-]+$")
TRUSTED_COMPARE = ("identical", "behind")
MAX_TAG_DEPTH = 5

Getter = Callable[[str], dict]


class TrustError(Exception):
    """The revision is not proven trusted, or the checkout cannot be made."""


@dataclass(frozen=True)
class Proof:
    sha: str
    reason: str


def _flag(value: str, *, default: bool) -> bool:
    text = value.strip().lower()
    if not text:
        return default
    if text in {"true", "1"}:
        return True
    if text in {"false", "0"}:
        return False
    raise TrustError(f"allow-run-commit must be true or false (got {value!r})")


def admitted_patterns(text: str) -> tuple[str, ...]:
    """The admitted tag patterns, one per non-empty line."""
    patterns = tuple(line.strip() for line in text.splitlines() if line.strip())
    for pattern in patterns:
        if pattern in {"*", "**"}:
            raise TrustError("admitted-tags must not admit every tag")
    return patterns


def validate_repository(repository: str) -> str:
    if REPOSITORY.fullmatch(repository) is None or any(
        part in {".", ".."} for part in repository.split("/")
    ):
        raise TrustError(f"repository must be owner/name (got {repository!r})")
    return repository


def relative_path(text: str) -> PurePosixPath:
    """The checkout directory relative to the workspace; "." is the workspace."""
    raw = text.strip() or "."
    path = PurePosixPath(raw)
    if path.is_absolute():
        raise TrustError(f"path must be relative to the workspace (got {raw!r})")
    if raw != "." and any(
        part in {".", ".."} or PATH_PART.fullmatch(part) is None
        for part in raw.split("/")
    ):
        raise TrustError(f"path must be plain relative directory names (got {raw!r})")
    return path


def fetch_depth(text: str) -> int:
    raw = text.strip() or "1"
    if not raw.isdigit() or int(raw) < 1:
        raise TrustError(f"fetch-depth must be a positive integer (got {text!r})")
    return int(raw)


def api_getter(token: str, api_url: str) -> Getter:
    """A GET that returns the decoded JSON object, or raises TrustError."""
    base = api_url.rstrip("/")

    def get(path: str) -> dict:
        request = urllib.request.Request(base + path)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - fixed https API base
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise TrustError(f"GitHub API {path} answered HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise TrustError(f"GitHub API {path} could not be read ({exc})") from exc
        if not isinstance(payload, dict):
            raise TrustError(f"GitHub API {path} did not return an object")
        return payload

    return get


def _quote(value: str) -> str:
    return urllib.parse.quote(value, safe="/")


def default_branch(get: Getter, repository: str) -> str:
    branch = get(f"/repos/{repository}").get("default_branch")
    if not isinstance(branch, str) or not branch:
        raise TrustError(f"{repository} reports no default branch")
    return branch


def prove_default_branch(get: Getter, repository: str, sha: str) -> Proof:
    branch = default_branch(get, repository)
    status = get(f"/repos/{repository}/compare/{_quote(branch)}...{sha}").get("status")
    if status in TRUSTED_COMPARE:
        return Proof(sha=sha, reason=f"default-branch:{status}")
    raise TrustError(
        f"{sha} is not reachable from {repository} {branch} (compare status: "
        f"{status!r}); refusing to check it out"
    )


def resolve_tag(get: Getter, repository: str, tag: str) -> str:
    """The commit SHA ``refs/tags/<tag>`` names, following annotated tags."""
    target = get(f"/repos/{repository}/git/ref/tags/{_quote(tag)}").get("object")
    for _ in range(MAX_TAG_DEPTH):
        if not isinstance(target, dict):
            break
        kind, sha = target.get("type"), target.get("sha")
        if not isinstance(sha, str) or SHA.fullmatch(sha) is None:
            break
        if kind == "commit":
            return sha
        if kind != "tag":
            break
        target = get(f"/repos/{repository}/git/tags/{sha}").get("object")
    raise TrustError(f"tag {tag!r} of {repository} does not resolve to a commit")


def prove(
    get: Getter,
    *,
    repository: str,
    ref: str,
    run_repository: str,
    run_sha: str,
    allow_run_commit: bool,
    tags: tuple[str, ...],
) -> Proof:
    """The proof that ``ref`` of ``repository`` is trusted, or TrustError."""
    validate_repository(repository)
    if SHA.fullmatch(ref):
        if (
            allow_run_commit
            and repository.lower() == run_repository.strip().lower()
            and ref == run_sha.strip()
        ):
            return Proof(sha=ref, reason="run-commit")
        return prove_default_branch(get, repository, ref)
    if tags and TAG.fullmatch(ref) and any(fnmatch.fnmatchcase(ref, p) for p in tags):
        return Proof(sha=resolve_tag(get, repository, ref), reason=f"tag:{ref}")
    raise TrustError(
        f"ref {ref!r} is neither a full 40-hex commit SHA nor an admitted tag; "
        "refusing to check it out"
    )


def git_env(token: str) -> dict[str, str]:
    """The environment that authenticates one git command to github.com."""
    env = dict(os.environ)
    env.pop(TOKEN_ENV, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if not token:
        return env
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    index = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    env[f"GIT_CONFIG_KEY_{index}"] = "http.https://github.com/.extraheader"
    env[f"GIT_CONFIG_VALUE_{index}"] = f"AUTHORIZATION: basic {basic}"
    env["GIT_CONFIG_COUNT"] = str(index + 1)
    return env


def prepare_destination(workspace: Path, path: PurePosixPath) -> Path:
    destination = workspace / Path(*path.parts) if path.parts else workspace
    if destination == workspace:
        if (workspace / ".git").exists():
            raise TrustError("the workspace is already a git checkout")
        workspace.mkdir(parents=True, exist_ok=True)
        return destination
    if destination.exists():
        raise TrustError(f"checkout path already exists: {path.as_posix()}")
    destination.mkdir(parents=True)
    return destination


def fetch(destination: Path, repository: str, sha: str, token: str, depth: int) -> None:
    """Fetch exactly the proven ``sha`` into ``destination`` and check it out."""
    url = f"https://github.com/{repository}.git"
    steps = (
        ("init", ["git", "init", "--quiet"], False),
        ("remote add", ["git", "remote", "add", "origin", url], False),
        (
            "fetch",
            [
                "git",
                "-c",
                "protocol.version=2",
                "fetch",
                "--quiet",
                "--no-tags",
                f"--depth={depth}",
                "origin",
                sha,
            ],
            True,
        ),
        ("checkout", ["git", "checkout", "--quiet", "--detach", "FETCH_HEAD"], False),
    )
    for label, command, authenticated in steps:
        env = git_env(token) if authenticated else git_env("")
        completed = subprocess.run(command, cwd=destination, env=env, check=False)
        if completed.returncode != 0:
            raise TrustError(f"git {label} failed ({completed.returncode})")
    probed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=destination,
        env=git_env(""),
        capture_output=True,
        text=True,
        check=False,
    )
    if probed.returncode != 0 or probed.stdout.strip() != sha:
        raise TrustError("the checked-out revision is not the proven commit")


def publish(values: dict[str, str]) -> None:
    handle = os.environ.get("GITHUB_OUTPUT")
    if not handle:
        return
    with open(handle, "a", encoding="utf-8") as stream:
        for name, value in values.items():
            stream.write(f"{name}={value}\n")


def main(get: Getter | None = None) -> int:
    token = os.environ.pop(TOKEN_ENV, "").strip()
    try:
        repository = validate_repository(os.environ.get(REPOSITORY_ENV, "").strip())
        ref = os.environ.get(REF_ENV, "").strip()
        path = relative_path(os.environ.get(PATH_ENV, "."))
        tags = admitted_patterns(os.environ.get(ADMITTED_TAGS_ENV, ""))
        allow_run_commit = _flag(os.environ.get(ALLOW_RUN_COMMIT_ENV, ""), default=True)
        depth = fetch_depth(os.environ.get(FETCH_DEPTH_ENV, "1"))
        workspace = Path(os.environ.get("GITHUB_WORKSPACE") or ".").resolve()
        getter = get or api_getter(
            token, os.environ.get("GITHUB_API_URL") or "https://api.github.com"
        )
        proof = prove(
            getter,
            repository=repository,
            ref=ref,
            run_repository=os.environ.get("GITHUB_REPOSITORY", ""),
            run_sha=os.environ.get("GITHUB_SHA", ""),
            allow_run_commit=allow_run_commit,
            tags=tags,
        )
        print(f"{repository}@{proof.sha} is trusted ({proof.reason})")
        destination = prepare_destination(workspace, path)
        fetch(destination, repository, proof.sha, token, depth)
        publish({"sha": proof.sha, "proof": proof.reason, "path": str(destination)})
    except TrustError as exc:
        print(f"::error title=Trusted checkout::{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

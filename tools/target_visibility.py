#!/usr/bin/env python3
"""A public repository runs public targets only (AGENTS.md section 111).

Core is public, so the job names, logs, step summaries, annotations and
artifacts of its runs are readable by anyone. A leg that checks another
repository out here publishes that repository's test ids, paths and findings.
This module is the one place that decides whether a target may run:

* the **host** is the repository the workflow runs in (``GITHUB_REPOSITORY``).
  A host GitHub says is private runs every target. A host that cannot be read
  counts as public;
* on a public host a **target** runs only when it is proven public: GitHub's
  live ``GET /repos/{owner}/{repo}`` answers 200 for that very name with
  ``private: false`` and no other ``visibility``. Private, unreadable, renamed,
  or a missing field all count as private. A target declared ``private: true``
  is left out whatever GitHub says; ``private: false`` in a declaration is
  never proof of anything.

A repository that calls Core's nightlies (AGENTS.md section 113) runs exactly one
target, itself: :func:`own_target`. It names no list and reads nobody else's.

Nothing here prints the name of a target that is not proven public: only counts.

The reads carry the job's own ``github.token``, which sees no other private
repository, so a private target answers 404 and no secret is needed to refuse it.

Three layers use it:

1. the planners (``nightly_sink.py``, ``promotion_canary.py``,
   ``pr_failure_harvest.py``) call :func:`select` before they resolve a target;
2. :data:`LEG_STEP` is the first step of every leg, for a matrix that was
   dispatched by hand or went stale, and :func:`gate` makes every later step
   that has a status function of its own (``always()``) wait for it;
3. ``run`` reads a finished or running workflow run back through the API and
   fails when a job or artifact names a repository that is not proven public.

Subcommands (standard library only; run with ``python3 -I``):

``run --run-id N``
    Layer 3, over this repository's run ``N``, every attempt.

``matrix``
    Layer 2 for a leg that calls a reusable workflow and so can hold no step:
    refuses the matrix in ``L9_MATRIX`` unless every entry may run.

``text FILE``
    Refuses a file about to be published (a step summary) that names a
    repository not proven public: the organization's ``owner/name`` form, or the
    bare name of any repository Core's own files know.

Exit codes: 0 every target may run, 1 refused, 2 invalid input or unreadable run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nightly_apply  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DECLARATION = Path(".l9/promotion-canary.json")
HOST_ENV = "GITHUB_REPOSITORY"
TOKEN_ENV = "L9_VISIBILITY_TOKEN"
#: ``true`` in a run of another repository that called Core's workflow.
SELF_ENV = "L9_NIGHTLY_SELF"
MATRIX_ENV = "L9_MATRIX"
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
RUN_ID = re.compile(r"[0-9]{1,20}")
PAGE_SIZE = 100
TRIES = 3
PAUSE = 2.0

PUBLIC = "public"
PRIVATE = "private"
UNKNOWN = "unknown"

#: ``owner/name`` -> (HTTP status, body) of ``GET /repos/{owner}/{name}``.
Read = Callable[[str], tuple[int, object]]


class VisibilityError(Exception):
    """An input or a run that cannot be judged."""


def github_read(token: str) -> Read:
    """The live read. A network failure or a 5xx is tried again, no other answer."""

    def read(repository: str) -> tuple[int, object]:
        path = f"/repos/{repository}"
        call = nightly_apply.http_transport(token, path)
        status, body = call("GET", path, None)
        for _ in range(TRIES - 1):
            if 0 < status < 500:
                break
            time.sleep(PAUSE)
            status, body = call("GET", path, None)
        return status, body

    return read


def classify(repository: str, status: int, body: object) -> str:
    """``public`` or ``private`` only when GitHub says so of this very name."""
    if (
        status != 200
        or not isinstance(body, Mapping)
        or str(body.get("full_name", "")).lower() != repository.lower()
    ):
        return UNKNOWN
    if body.get("private") is True:
        return PRIVATE
    if body.get("private") is False and body.get("visibility", PUBLIC) == PUBLIC:
        return PUBLIC
    return UNKNOWN


@dataclass
class Visibility:
    """Live visibility of the host and of targets, each read at most once."""

    host: str
    read: Read
    _seen: dict[str, str] = field(default_factory=dict)

    def of(self, repository: str) -> str:
        key = repository.lower()
        if key not in self._seen:
            self._seen[key] = (
                classify(repository, *self.read(repository))
                if REPOSITORY.fullmatch(repository) and ".." not in repository
                else UNKNOWN
            )
        return self._seen[key]

    def host_private(self) -> bool:
        return self.of(self.host) == PRIVATE

    def public(self, repository: str) -> bool:
        return self.of(repository) == PUBLIC


def from_env(env: Mapping[str, str], token_env: str = TOKEN_ENV) -> Visibility:
    return Visibility(env.get(HOST_ENV, ""), github_read(env.get(token_env, "")))


def own_target(
    env: Mapping[str, str], token_env: str = TOKEN_ENV
) -> dict[str, Any] | None:
    """The calling repository as its own and only target; ``None`` in Core's run.

    At the run's own commit, on its default branch: every job of one night then
    judges one revision, and GitHub's record of the run names it. ``private`` says
    which token reads a target, not its visibility: this one is read with the job's
    own ``github.token``, never with the organization's.
    """
    if env.get(SELF_ENV, "").strip().lower() != "true":
        return None
    visibility = from_env(env, token_env)
    host, revision = visibility.host, env.get("GITHUB_SHA", "").strip()
    if not REPOSITORY.fullmatch(host) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise VisibilityError("the run names no repository and commit")
    status, body = visibility.read(host)
    branch = body.get("default_branch") if isinstance(body, Mapping) else None
    if status != 200 or not isinstance(branch, str) or not branch:
        raise VisibilityError(
            f"the calling repository cannot be read (HTTP {status}): the calling job "
            "must grant contents: read"
        )
    if env.get("GITHUB_REF", "") != f"refs/heads/{branch}":
        raise VisibilityError(f"a nightly runs on the default branch, {branch}, only")
    return {
        "repository": host,
        "branch": branch,
        "private": False,
        "revision": revision,
        "nightly": True,
        "canary": False,
    }


@dataclass(frozen=True)
class Selection:
    """The entries that may run here, and how many may not."""

    kept: list[dict[str, Any]]
    #: Every entry left out, whatever the reason.
    omitted: int = 0
    #: Of those, the ones declared public that GitHub did not confirm. Never a
    #: quiet gap: the caller fails its run on them.
    unproven: int = 0

    def notice(self) -> str:
        return (
            f"{self.omitted} declared target(s) left out: this repository is public "
            "and they are not proven public"
        )

    def problem(self) -> str:
        return (
            f"{self.unproven} target(s) declared public could not be proven public "
            "on GitHub and did not run"
        )


def select(entries: Iterable[dict[str, Any]], visibility: Visibility) -> Selection:
    """The entries (``repository``, ``private``) this host may run."""
    entries = list(entries)
    if visibility.host_private():
        return Selection(entries)
    kept = []
    omitted = unproven = 0
    for entry in entries:
        if entry.get("private") is False and visibility.public(entry["repository"]):
            kept.append(entry)
            continue
        omitted += 1
        unproven += entry.get("private") is False
    return Selection(kept, omitted, unproven)


# --- the leg's own refusal --------------------------------------------------------

LEG_ID = "target_visibility"
LEG_PASSED = f"steps.{LEG_ID}.outcome == 'success'"

#: The first step of every per-target leg, in each workflow byte for byte
#: (tests/tools/test_target_visibility.py). It runs before any checkout, so it
#: carries its own copy of :func:`classify`.
LEG_STEP = """\
      # A public repository runs public targets only (AGENTS.md section 111).
      # tools/target_visibility.py LEG_STEP, byte for byte: first in the leg, so
      # no checkout and no secret comes before it.
      - id: target_visibility
        name: Refuse a target that is not proven public
        env:
          HOST: ${{ github.repository }}
          TARGET: ${{ matrix.repository }}
          DECLARED_PRIVATE: ${{ matrix.private }}
          READ_TOKEN: ${{ github.token }}
        run: |
          set -euo pipefail
          python3 -I - <<'PY'
          import json
          import os
          import sys
          import time
          import urllib.error
          import urllib.request

          API = os.environ.get("GITHUB_API_URL") or "https://api.github.com"


          def visibility(repository):
              request = urllib.request.Request(
                  API + "/repos/" + repository,
                  headers={
                      "Accept": "application/vnd.github+json",
                      "Authorization": "Bearer " + os.environ["READ_TOKEN"],
                      "X-GitHub-Api-Version": "2022-11-28",
                  },
              )
              body = None
              for attempt in range(3):
                  if attempt:
                      time.sleep(2)
                  try:
                      with urllib.request.urlopen(request, timeout=20) as response:
                          body = json.load(response)
                      break
                  except urllib.error.HTTPError as error:
                      if error.code < 500:
                          return "unknown"
                  except (OSError, ValueError):
                      continue
              if not isinstance(body, dict) or str(body.get("full_name", "")).lower() != repository.lower():
                  return "unknown"
              if body.get("private") is True:
                  return "private"
              if body.get("private") is False and body.get("visibility", "public") == "public":
                  return "public"
              return "unknown"


          if visibility(os.environ["HOST"]) == "private":
              print("This repository is private: any target may run here.")
              sys.exit(0)
          if os.environ["DECLARED_PRIVATE"] == "false" and visibility(os.environ["TARGET"]) == "public":
              print("The target is public.")
              sys.exit(0)
          print("::error title=Target visibility::this repository is public and the target is not proven public: nothing runs")
          sys.exit(1)
          PY

"""

_STATUS_IF = re.compile(
    r"(?m)^(?P<lead> {8}if: (?:\$\{\{ )?)(?P<status>always\(\)|!cancelled\(\))"
    r"(?! && steps\.target_visibility\.)"
)
#: The folded form org-ci.yml writes: ``if: >-`` and the function on its own line.
_STATUS_FOLDED = re.compile(
    r"(?m)^(?P<lead> {10})(?P<status>always\(\)|!cancelled\(\)) &&$"
)


def gate(steps: str) -> str:
    """``steps`` whose status-function steps wait for :data:`LEG_STEP`.

    A step without a status function never runs after a refused first step. One
    that says ``always()`` or ``!cancelled()`` would, so it asks for the first
    step's success as well. Applying it twice changes nothing.
    """
    steps = _STATUS_IF.sub(rf"\g<lead>\g<status> && {LEG_PASSED}", steps)
    return _STATUS_FOLDED.sub(rf"\g<lead>\g<status> && {LEG_PASSED} &&", steps)


#: The last job of both nightlies: what this run already published.
RUN_AUDIT_JOB = """\

  # A public repository runs public targets only (AGENTS.md section 111). The
  # plan and every leg refuse a private target; this job reads the run back
  # and fails when a job or an artifact still names one. It prints counts only.
  public_targets:
    name: No private target in this run
    needs: [@@NEEDS@@]
    if: always() && github.repository == 'Quantum-L9/l9-ci-core'
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    permissions:
      contents: read
      actions: read
    steps:
      - uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4.2.0
        with:
          persist-credentials: false
      - name: Judge the run's job and artifact names
        env:
          L9_VISIBILITY_TOKEN: ${{ github.token }}
        run: |
          set -euo pipefail
          python3 -I tools/target_visibility.py run --run-id "${GITHUB_RUN_ID}"
"""


def run_audit_job(needs: Sequence[str]) -> str:
    return RUN_AUDIT_JOB.replace("@@NEEDS@@", ", ".join(needs))


# --- what a run published -----------------------------------------------------------


def slug(text: str) -> str:
    """The form artifact names use for a repository, whichever tool wrote it."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def declared_repositories(root: Path) -> list[str]:
    try:
        data = json.loads((root / DECLARATION).read_text(encoding="utf-8"))
        return [str(entry["repository"]) for entry in data["repositories"]]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise VisibilityError(f"{DECLARATION} unreadable: {error}") from error


def judge_names(
    jobs: Sequence[str],
    artifacts: Sequence[str],
    declared: Sequence[str],
    visibility: Visibility,
) -> tuple[int, int]:
    """(repositories named, how many of them are not proven public).

    A job names a repository as ``owner/name``. An artifact carries its slug
    after the organization's, at the end or before the run id and attempt. A slug that
    belongs to no repository known here cannot be proven public, so it counts.
    """
    named = {match.lower(): match for job in jobs for match in REPOSITORY.findall(job)}
    known: dict[str, list[str]] = {}
    for repository in {*named.values(), *declared, visibility.host}:
        known.setdefault(slug(repository), []).append(repository)
    prefix = slug(visibility.host.split("/", 1)[0]) + "-"
    refused = {key for key, name in named.items() if not visibility.public(name)}
    total = set(named)
    for artifact in artifacts:
        found = re.search(rf"(?:^|-)({re.escape(prefix)}.+)$", slug(artifact))
        if found is None:
            continue
        tail = found.group(1)
        if tail not in known:
            tail = re.sub(r"(?:-[0-9]+){1,2}$", "", tail)
        owners = known.get(tail, [])
        total |= {name.lower() for name in owners} or {tail}
        if not owners or not all(visibility.public(name) for name in owners):
            refused |= {name.lower() for name in owners} or {tail}
    return len(total), len(refused)


def judge_text(
    text: str, known: Iterable[str], visibility: Visibility
) -> tuple[int, int]:
    """(repositories ``text`` names, how many of them are not proven public)."""
    owner = re.escape(visibility.host.split("/", 1)[0])
    named = {
        found.rstrip(".").lower(): found.rstrip(".")
        for found in re.findall(rf"(?i)\b{owner}/[a-z0-9._-]+", text)
    }
    for repository in known:
        bare = re.escape(repository.split("/", 1)[1])
        if re.search(rf"(?i)(?<![\w.-]){bare}(?![\w-]|\.\w)", text):
            named.setdefault(repository.lower(), repository)
    return len(named), sum(not visibility.public(name) for name in named.values())


def _listed(call: nightly_apply.Transport, path: str, key: str) -> list[str]:
    """Every ``name`` of one paginated listing of the run."""
    names: list[str] = []
    page = 1
    while True:
        joint = "&" if "?" in path else "?"
        status, body = call(
            "GET", f"{path}{joint}per_page={PAGE_SIZE}&page={page}", None
        )
        batch = body.get(key) if isinstance(body, Mapping) else None
        if status != 200 or not isinstance(batch, list):
            raise VisibilityError(f"the run's {key} cannot be read (HTTP {status})")
        names += [str(item.get("name", "")) for item in batch]
        if len(batch) < PAGE_SIZE:
            return names
        page += 1


def judge_run(
    run_id: str,
    call: nightly_apply.Transport,
    visibility: Visibility,
    root: Path = ROOT,
) -> tuple[bool, str]:
    """(clean, the line to print) for one run of the host repository."""
    if not RUN_ID.fullmatch(run_id):
        raise VisibilityError("the run id is not a number")
    if visibility.host_private():
        return True, "This repository is private: nothing it runs is public."
    base = f"/repos/{visibility.host}/actions/runs/{run_id}"
    jobs = _listed(call, f"{base}/jobs?filter=all", "jobs")
    artifacts = _listed(call, f"{base}/artifacts", "artifacts")
    total, refused = judge_names(
        jobs, artifacts, declared_repositories(root), visibility
    )
    return refused == 0, (
        f"{len(jobs)} job(s) and {len(artifacts)} artifact(s) name {total} "
        f"repositories; {refused} not proven public"
    )


# --- command line -------------------------------------------------------------------


def _cmd_run(args: argparse.Namespace) -> int:
    visibility = from_env(os.environ)
    if not REPOSITORY.fullmatch(visibility.host):
        raise VisibilityError(f"{HOST_ENV} is not owner/name")
    call = nightly_apply.http_transport(
        os.environ.get(TOKEN_ENV, ""), f"/repos/{visibility.host}/"
    )
    clean, line = judge_run(args.run_id, call, visibility)
    print(line if clean else f"::error title=Target visibility::{line}")
    return 0 if clean else 1


def _cmd_text(args: argparse.Namespace) -> int:
    visibility = from_env(os.environ)
    if not REPOSITORY.fullmatch(visibility.host):
        raise VisibilityError(f"{HOST_ENV} is not owner/name")
    if visibility.host_private():
        print("This repository is private: nothing it publishes is public.")
        return 0
    planner = nightly_apply.planner
    try:
        text = planner.confined(args.file).read_text(encoding="utf-8")
        members = planner.load_registry_projection().members
    except (OSError, ValueError) as error:
        raise VisibilityError(
            f"the text cannot be judged ({type(error).__name__})"
        ) from error
    known = {*members, *declared_repositories(ROOT)}
    total, refused = judge_text(text, known, visibility)
    line = f"the text names {total} repositories; {refused} not proven public"
    print(f"::error title=Target visibility::{line}" if refused else line)
    return 1 if refused else 0


def _cmd_matrix(_args: argparse.Namespace) -> int:
    try:
        include = json.loads(os.environ.get(MATRIX_ENV, ""))["include"]
        # One entry per repository, private if any of its legs says so.
        targets: dict[str, dict[str, Any]] = {}
        for leg in include:
            entry = targets.setdefault(
                str(leg["repository"]).lower(), {**leg, "private": False}
            )
            if leg.get("private") is not False:
                entry["private"] = True
    except (ValueError, KeyError, TypeError) as error:
        raise VisibilityError(
            f"{MATRIX_ENV} is not a matrix ({type(error).__name__})"
        ) from error
    chosen = select(targets.values(), from_env(os.environ))
    print(f"{len(chosen.kept)} of {len(targets)} planned repositories may run here")
    if chosen.omitted:
        print(f"::error title=Target visibility::{chosen.notice()}")
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="judge what one workflow run names")
    run.add_argument("--run-id", required=True)
    run.set_defaults(handler=_cmd_run)
    matrix = commands.add_parser("matrix", help="refuse a matrix that may not run")
    matrix.set_defaults(handler=_cmd_matrix)
    text = commands.add_parser("text", help="judge a file about to be published")
    text.add_argument("file")
    text.set_defaults(handler=_cmd_text)
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except VisibilityError as error:
        print(f"::error title=Target visibility::{error}")
        return 2


if __name__ == "__main__":
    sys.exit(main())

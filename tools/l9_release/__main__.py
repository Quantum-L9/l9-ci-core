"""Release engine CLI.

    python3 -m tools.l9_release [--workspace DIR] [--repository OWNER/NAME]
                                [--commit REV] [--remote NAME] STAGE [...]

    plan                                      decide pending work (read-only)
    qualify-tests                             print the qualification of main's
                                              nightly test receipt (never refuses)
    build   --out DIR --scratch DIR --phases {verified-upstream,run}
            [--test-receipt FILE]             skip only `test` when FILE qualifies
    publish --dist DIR                        perform pending work, then verify
    verify  [--dist DIR]                      re-download and check everything

``qualify-tests`` reads Core's nightly receipts with the token in
``L9_RELEASE_RECEIPT_TOKEN``, and the target's own with ``L9_RELEASE_OWN_RECEIPT_TOKEN``
when it is set, and always prints its record to stdout and exits ``0``: a
refused qualification means the build runs every phase. ``plan`` writes its decision to ``$GITHUB_OUTPUT`` when set (``configured``
is ``false`` for a repository without ``.l9/release.json``, which is not an
error). Exit codes: ``0`` done, ``1`` refused by a precondition, ``2`` tool,
transport or contract failure.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
from collections.abc import Sequence

from . import gitops, suite_receipt
from .build import PHASE_MODES, build
from .config import ReleaseConfig, config_at, load_config, refuse_core_repository
from .errors import ReleaseInfrastructureError, ReleaseRefused
from .github import GitHubReleases, Transport, default_transport
from .plan import plan
from .publish import publish, verify


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="l9-release")
    parser.add_argument("--workspace", type=pathlib.Path, default=pathlib.Path.cwd())
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--remote", default="origin")
    stages = parser.add_subparsers(dest="stage", required=True)
    stages.add_parser("plan")
    build_stage = stages.add_parser("build")
    build_stage.add_argument("--out", type=pathlib.Path, required=True)
    build_stage.add_argument("--scratch", type=pathlib.Path, required=True)
    build_stage.add_argument("--phases", choices=PHASE_MODES, required=True)
    build_stage.add_argument("--test-receipt", type=pathlib.Path)
    stages.add_parser("qualify-tests")
    publish_stage = stages.add_parser("publish")
    publish_stage.add_argument("--dist", type=pathlib.Path, required=True)
    verify_stage = stages.add_parser("verify")
    verify_stage.add_argument("--dist", type=pathlib.Path)
    return parser


def _write_outputs(fields: dict[str, str]) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if not target:
        return
    with open(target, "a", encoding="utf-8") as stream:
        for key, value in fields.items():
            if "\n" in value:
                raise ReleaseInfrastructureError(f"output {key} spans lines")
            stream.write(f"{key}={value}\n")


def _releases(repository: str | None, transport: Transport | None) -> GitHubReleases:
    if not repository:
        raise ReleaseInfrastructureError(
            "--repository or GITHUB_REPOSITORY is required"
        )
    return GitHubReleases(repository, transport or default_transport())


def run(
    argv: Sequence[str] | None = None,
    transport: Transport | None = None,
) -> int:
    arguments = build_parser().parse_args(argv)
    workspace: pathlib.Path = arguments.workspace.resolve()
    refuse_core_repository(arguments.repository)
    config: ReleaseConfig | None = load_config(workspace)
    if config is None:
        print("l9-release: no .l9/release.json; this repository does not release")
        if arguments.stage == "plan":
            _write_outputs({"configured": "false", "work_pending": "false"})
            return 0
        raise ReleaseRefused("no .l9/release.json")
    commit = gitops.resolve_commit(workspace, arguments.commit)
    if commit != gitops.head_commit(workspace):
        # A release resumed at its tagged commit follows what that commit declared.
        config = config_at(workspace, commit)

    if arguments.stage == "plan":
        decided = plan(
            workspace,
            config,
            commit,
            arguments.remote,
            _releases(arguments.repository, transport),
        )
        # `commit` is the plan's own: a resumed release is built and published
        # at the commit already tagged, and one whose head would start no workflow
        # at the commit before it, not at the one asked about.
        print(json.dumps(decided.outputs(), indent=2, sort_keys=True))
        _write_outputs({"configured": "true", **decided.outputs()})
    elif arguments.stage == "build":
        result = build(
            workspace,
            config,
            commit,
            arguments.out.resolve(),
            arguments.scratch.resolve(),
            arguments.phases,
            arguments.test_receipt.resolve() if arguments.test_receipt else None,
            arguments.repository,
        )
        for name, digest in result.artifacts.items():
            print(f"{digest}  {name}")
        print(
            f"build: {result.version} at {result.commit} reproducible across 2 rounds"
        )
    elif arguments.stage == "qualify-tests":
        record = suite_receipt.qualify(
            workspace,
            arguments.repository or "",
            commit,
            suite_receipt.api_from_token(
                os.environ.get("L9_RELEASE_RECEIPT_TOKEN", "")
            ),
            own_api=suite_receipt.api_from_token(
                os.environ.get("L9_RELEASE_OWN_RECEIPT_TOKEN", "")
            ),
        )
        # The record goes to stdout only: the engine writes no file at a path
        # it was handed, and the caller redirects it where it wants it.
        print(json.dumps(record, indent=2, sort_keys=True))
    elif arguments.stage == "publish":
        publish(
            workspace,
            config,
            commit,
            arguments.dist.resolve(),
            arguments.remote,
            _releases(arguments.repository, transport),
        )
    else:
        verify(
            workspace,
            config,
            commit,
            arguments.remote,
            _releases(arguments.repository, transport),
            arguments.dist.resolve() if arguments.dist else None,
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return run(argv)
    except ReleaseRefused as error:
        print(f"l9-release: refused: {error}", file=sys.stderr)
        return 1
    except ReleaseInfrastructureError as error:
        print(f"l9-release: error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

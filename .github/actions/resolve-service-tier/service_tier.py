"""Resolve the pull-request service tier from a consumer's admitted deep entry point.

Dormant capability (AGENTS.md §54). No workflow references this action yet; the
operator's activation PR adds the resolver job and the ``Services (central
Core)`` job to org-ci.yml (docs/ACTIVATION.md).

Single source of truth (operator decision, #377 option A): the service
containers and test environment come from the job of the repository's admitted
deep entry point (``.github/nightly/deep-entrypoints.json``) that declares
``services:``, read at the pull request's *base* revision so a pull request
cannot change its own services. Core holds no copy of the pins.

Two modes, each writing GitHub step outputs:

``--resolve``
    ``admitted`` (``true``/``false``), ``entrypoint``, ``contract``, and for
    each fixed service id (``neo4j``, ``postgres``) ``<id>-image``,
    ``<id>-ports`` (JSON list), ``<id>-options`` and ``<id>-env`` (JSON
    object). An absent service has an empty image, which GitHub documents as
    "the service will not start". ``env`` is the JSON object of the test step's
    environment. Any image not pinned by ``@sha256:<64 hex>``, any expression,
    any unsupported key and any service id outside the fixed set is refused.

``--check-leaf``
    Proves the consumer's ``Repo.mk`` declares ``repo-test-services``
    unconditionally, ``.PHONY``, with an unconditional recipe or prerequisite,
    using the same ``implemented_leaves`` as repository-contract admission.

Standard library plus PyYAML at the pin in requirements-ci.txt, which action.yml
installs into its own virtual environment (no ambient runner package is used).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

CORE_ROOT = Path(__file__).resolve().parents[3]
CORE_TOOLS = CORE_ROOT / "tools"
if str(CORE_TOOLS) not in sys.path:
    sys.path.insert(0, str(CORE_TOOLS))

from l9_repo.contract import (  # noqa: E402
    ContractError,
    _unconditional_text,
    implemented_leaves,
    make_phony_targets,
    make_target_declarations,
)
from nightly_dispatch import FixtureError, load_entrypoints  # noqa: E402

#: The service ids the Services job declares. GitHub's availability table lets
#: ``jobs.<id>.services`` read ``needs`` outputs, but whether a whole map may
#: come from one ``fromJSON`` is not documented, so the job names fixed ids.
SERVICE_IDS: tuple[str, ...] = ("neo4j", "postgres")
SERVICE_KEYS = frozenset({"image", "env", "ports", "options"})
SERVICES_LEAF = "repo-test-services"
REPO_MK = Path("Repo.mk")
DEEP_TARGET = re.compile(r"(?m)^\s*make\s+test-deep\s*$")
PINNED_IMAGE = re.compile(
    r"^[a-z0-9]+(?:[._/-][a-z0-9]+)*(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
    r"@sha256:[0-9a-f]{64}$"
)
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PORT = re.compile(r"^[0-9]{1,5}(?::[0-9]{1,5})?$")


class ServiceTierError(ValueError):
    """The entry point cannot be resolved into a pinned, literal service tier."""


@dataclass(frozen=True)
class ServiceTier:
    entrypoint: str
    contract: str
    services: dict[str, dict[str, Any]]
    env: dict[str, str]


def _literal(value: object, where: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ServiceTierError(f"{where} must be a string")
    text = str(value)
    if "${{" in text:
        raise ServiceTierError(
            f"{where} is an expression; the service tier copies only literal values"
        )
    return text


def _env(value: object, where: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ServiceTierError(f"{where} must be a mapping")
    out: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not _ENV_NAME.match(key):
            raise ServiceTierError(f"{where} has an invalid variable name {key!r}")
        out[key] = _literal(item, f"{where}.{key}")
    return out


def _service(name: str, body: object) -> dict[str, Any]:
    where = f"services.{name}"
    if not isinstance(body, dict):
        raise ServiceTierError(f"{where} must be a mapping")
    unknown = sorted(set(body) - SERVICE_KEYS)
    if unknown:
        raise ServiceTierError(f"{where} has unsupported key(s): {', '.join(unknown)}")
    image = _literal(body.get("image"), f"{where}.image")
    if not PINNED_IMAGE.match(image):
        raise ServiceTierError(f"{where}.image {image!r} is not pinned by @sha256")
    ports_raw = body.get("ports", [])
    if not isinstance(ports_raw, list):
        raise ServiceTierError(f"{where}.ports must be a list")
    ports = [_literal(port, f"{where}.ports") for port in ports_raw]
    for port in ports:
        if not _PORT.match(port):
            raise ServiceTierError(
                f"{where}.ports entry {port!r} is not a port mapping"
            )
    options = body.get("options", "")
    options = "" if options is None else _literal(options, f"{where}.options")
    return {
        "image": image,
        "ports": ports,
        "options": options,
        "env": _env(body.get("env"), f"{where}.env"),
    }


def extract(
    workflow_text: str, entrypoint: str
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """The services and test-step env of the entry point's one service job."""

    # BaseLoader keeps every scalar a string, as GitHub reads the file: a
    # YAML 1.1 resolver would turn the port mapping `7687:7687` into a
    # base-60 integer.
    try:
        workflow = yaml.load(workflow_text, Loader=yaml.BaseLoader)  # noqa: S506 - BaseLoader constructs only str/list/dict
    except yaml.YAMLError as error:
        raise ServiceTierError(f"{entrypoint} is not valid YAML: {error}") from error
    jobs = workflow.get("jobs") if isinstance(workflow, dict) else None
    if not isinstance(jobs, dict):
        raise ServiceTierError(f"{entrypoint} has no jobs")
    with_services = [
        (name, job)
        for name, job in jobs.items()
        if isinstance(job, dict) and "services" in job
    ]
    if len(with_services) != 1:
        raise ServiceTierError(
            f"{entrypoint} must have exactly one job with services (found {len(with_services)})"
        )
    job_name, job = with_services[0]
    declared = job["services"]
    if not isinstance(declared, dict) or not declared:
        raise ServiceTierError(f"{entrypoint} job {job_name} declares no services")
    outside = sorted(set(declared) - set(SERVICE_IDS))
    if outside:
        raise ServiceTierError(
            f"{entrypoint} job {job_name} declares service id(s) the Services job does "
            f"not carry: {', '.join(outside)} (fixed ids: {', '.join(SERVICE_IDS)})"
        )
    services = {name: _service(name, body) for name, body in declared.items()}
    steps = job.get("steps")
    if not isinstance(steps, list):
        raise ServiceTierError(f"{entrypoint} job {job_name} has no steps")
    deep = [
        step
        for step in steps
        if isinstance(step, dict) and DEEP_TARGET.search(str(step.get("run", "")))
    ]
    if len(deep) != 1:
        raise ServiceTierError(
            f"{entrypoint} job {job_name} must run `make test-deep` in exactly one step "
            f"(found {len(deep)})"
        )
    env = {
        **_env(job.get("env"), f"jobs.{job_name}.env"),
        **_env(deep[0].get("env"), "test step env"),
    }
    return services, env


def admitted_entrypoint(
    repository: str, entrypoints_path: Path | None = None
) -> tuple[str, str] | None:
    """(workflow, contract) of ``repository``'s admitted deep entry point, or None."""

    try:
        entries = (
            load_entrypoints()
            if entrypoints_path is None
            else load_entrypoints(entrypoints_path)
        )
    except FixtureError as error:
        raise ServiceTierError(f"deep entrypoints unreadable: {error}") from error
    for entry in entries:
        if entry.repository.casefold() == repository.casefold():
            return entry.workflow, entry.contract
    return None


def read_at(workspace: Path, revision: str, path: str) -> str:
    """``path`` as committed at ``revision`` in the consumer checkout."""

    if not FULL_SHA.match(revision):
        raise ServiceTierError(f"base revision {revision!r} is not a full commit id")
    result = subprocess.run(
        ["git", "show", f"{revision}:{path}"],
        cwd=workspace,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise ServiceTierError(
            f"{path} is not readable at base {revision}: {result.stderr.strip()}"
        )
    return result.stdout


def resolve(
    repository: str,
    workspace: Path,
    base: str,
    entrypoints_path: Path | None = None,
) -> ServiceTier | None:
    """The service tier for ``repository`` at ``base``; None when not admitted."""

    if not _REPOSITORY.match(repository):
        raise ServiceTierError(f"repository {repository!r} is not owner/name")
    admitted = admitted_entrypoint(repository, entrypoints_path)
    if admitted is None:
        return None
    workflow, contract = admitted
    services, env = extract(read_at(workspace, base, workflow), workflow)
    return ServiceTier(workflow, contract, services, env)


def outputs(tier: ServiceTier | None) -> dict[str, str]:
    """The step outputs the Services job reads with ``fromJSON``."""

    out = {
        "admitted": "false" if tier is None else "true",
        "entrypoint": "" if tier is None else tier.entrypoint,
        "contract": "" if tier is None else tier.contract,
        "env": json.dumps({} if tier is None else tier.env, sort_keys=True),
    }
    for name in SERVICE_IDS:
        body = None if tier is None else tier.services.get(name)
        out[f"{name}-image"] = "" if body is None else body["image"]
        out[f"{name}-ports"] = json.dumps([] if body is None else body["ports"])
        out[f"{name}-options"] = "" if body is None else body["options"]
        out[f"{name}-env"] = json.dumps(
            {} if body is None else body["env"], sort_keys=True
        )
    return out


def check_leaf(text: str, leaf: str = SERVICES_LEAF) -> None:
    """``leaf`` is declared, ``.PHONY`` and implemented, all unconditionally."""

    unconditional = _unconditional_text(text)
    declared = {target for _, target in make_target_declarations(unconditional)}
    if leaf not in declared:
        raise ContractError(f"Repo.mk is missing the service-tier target: {leaf}")
    if leaf not in make_phony_targets(unconditional):
        raise ContractError(
            f"Repo.mk service-tier target {leaf} must be declared .PHONY"
        )
    if leaf not in implemented_leaves(unconditional, (leaf,)):
        raise ContractError(
            f"Repo.mk service-tier target {leaf} declares no unconditional recipe "
            "or prerequisite; a leaf that does nothing cannot run the service tier"
        )


def render_outputs(values: Mapping[str, str]) -> str:
    """Step outputs in GitHub's delimiter form, so a multi-line value (a literal
    block ``options``) stays one output. A value that contains its delimiter
    line is refused rather than truncated."""

    lines = []
    for key, value in values.items():
        delimiter = f"L9_{key.upper().replace('-', '_')}_EOF"
        if delimiter in value.splitlines():
            raise ServiceTierError(f"output {key} contains its delimiter {delimiter}")
        lines.append(f"{key}<<{delimiter}\n{value}\n{delimiter}\n")
    return "".join(lines)


def _write_outputs(values: Mapping[str, str]) -> None:
    target = os.environ.get("GITHUB_OUTPUT", "").strip()
    lines = render_outputs(values)
    if target:
        with open(target, "a", encoding="utf-8") as stream:
            stream.write(lines)
    else:
        sys.stdout.write(lines)


def main(argv: list[str]) -> int:
    workspace = Path(os.environ.get("L9_REPOSITORY_WORKSPACE", ".")).resolve()
    if argv == ["--resolve"]:
        repository = os.environ.get("L9_REPOSITORY_IDENTITY", "").strip()
        base = os.environ.get("L9_SERVICE_TIER_BASE", "").strip()
        try:
            values = outputs(resolve(repository, workspace, base))
            _write_outputs(values)
        except ServiceTierError as error:
            print(f"::error title=Service tier::{error}")
            return 1
        print(
            "service tier: "
            + (
                "not admitted"
                if values["admitted"] == "false"
                else values["entrypoint"]
            )
        )
        return 0
    if argv == ["--check-leaf"]:
        path = workspace / REPO_MK
        if path.is_symlink() or not path.is_file():
            print(
                f"::error title=Service tier::missing repository implementation: {REPO_MK}"
            )
            return 1
        try:
            check_leaf(path.read_text(encoding="utf-8", errors="replace"))
        except ContractError as error:
            print(f"::error title=Service tier::{error}")
            return 1
        print(f"service tier: {SERVICES_LEAF} admitted")
        return 0
    print("usage: service_tier.py --resolve | --check-leaf", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

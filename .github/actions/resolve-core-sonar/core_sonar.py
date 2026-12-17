"""Resolve whether, and how, Core runs a consumer's SonarQube Cloud scan.

CORE-SONAR (Fix B): Core's Analyze run already checks the consumer out and
runs its tests, and exports their Cobertura coverage (CORE-COV). A consumer
that opts in through ``.l9/core-sonar.json`` gets its Sonar scan from Core,
fed that same coverage, so no consumer carries a ``workflow_run`` job that
checks out pull-request code while holding a secret.

Trust rules, all decided here and tested in ``tests/actions/test_core_sonar.py``:

- The opt-in and every value that steers the scanner (host, organization,
  project key, quality gate) are read from the consumer's default branch,
  never from the revision under analysis. So is the base
  ``sonar-project.properties``, and Core strips from it every key that could
  redirect the scanner or name a credential, then sets host, organization and
  key itself.
- Eligibility is decided from the event payload, never from whether a token
  happens to be empty: a pull request from a fork, or any run Dependabot
  triggered, is never scanned.
- A missing or malformed opt-in file never fails the run: no file means not
  opted in; a malformed one is reported and not scanned.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = "l9.core-sonar/v1"
CONFIG_PATH = ".l9/core-sonar.json"
PROPERTIES_PATH = "sonar-project.properties"
QUALITY_GATES = ("advisory", "blocking")
DEPENDABOT = "dependabot[bot]"
SCANNED_EVENTS = ("pull_request", "merge_group", "push")
_KEYS = {"schema", "host_url", "organization", "project_key", "quality_gate"}
_HOST = re.compile(r"https://[A-Za-z0-9.-]+(?::\d{1,5})?/?")
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,399}")
#: The default-branch ref the caller fetched: a branch or remote-tracking ref,
#: never an option, a revision expression or a path outside refs/.
REMOTE_PREFIX = "refs/remotes/origin/"
_DEFAULT_REF = re.compile(
    r"refs/remotes/origin/[A-Za-z0-9_][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)*"
)
#: A properties key ends at the first separator: whitespace, ``=`` or ``:``.
_PROPERTY_KEY = re.compile(r"[^\s=:]+")
SETTINGS_DIRNAME = "l9-core-sonar"
#: Quantum-L9/.github ADR-0021: CI omits the docs folder organization-wide.
#: Root-anchored: a nested `**/docs/**` stays analyzed.
DOCS_EXCLUSION = "docs/**"
EXCLUSION_KEYS = ("sonar.exclusions", "sonar.coverage.exclusions")
#: Properties Core owns or never forwards: the scanner's destination, its
#: credentials, and anything that reroutes its traffic.
_STRIPPED = re.compile(
    r"sonar\.(host\.url|projectKey|organization|token|login|password"
    r"|scanner\..*|ws\..*|region)"
    r"|http\..*|https\..*|proxy.*",
    re.IGNORECASE,
)


class ConfigError(ValueError):
    """The default branch's opt-in file is not a valid l9.core-sonar/v1."""


@dataclass(frozen=True)
class SonarConfig:
    host_url: str
    organization: str
    project_key: str
    quality_gate: str


def parse_config(text: str) -> SonarConfig:
    """Parse ``.l9/core-sonar.json``; any unknown key or bad value is refused."""
    try:
        document: Any = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{CONFIG_PATH} is not JSON: {exc.msg}") from exc
    if not isinstance(document, dict):
        raise ConfigError(f"{CONFIG_PATH} must be a JSON object")
    unknown = sorted(set(document) - _KEYS)
    if unknown:
        raise ConfigError(f"{CONFIG_PATH} has unknown keys: {', '.join(unknown)}")
    if document.get("schema") != SCHEMA:
        raise ConfigError(f"{CONFIG_PATH} schema must be {SCHEMA}")
    host = document.get("host_url", "https://sonarcloud.io")
    if not isinstance(host, str) or not _HOST.fullmatch(host):
        raise ConfigError(f"{CONFIG_PATH} host_url must be an https origin")
    values = {}
    for key in ("organization", "project_key"):
        value = document.get(key)
        if not isinstance(value, str) or not _SLUG.fullmatch(value):
            raise ConfigError(f"{CONFIG_PATH} {key} is missing or malformed")
        values[key] = value
    gate = document.get("quality_gate", "advisory")
    if gate not in QUALITY_GATES:
        raise ConfigError(f"{CONFIG_PATH} quality_gate must be advisory or blocking")
    return SonarConfig(
        host.rstrip("/"), values["organization"], values["project_key"], gate
    )


def eligibility(
    event_name: str, payload: dict[str, Any], actor: str, repository: str
) -> str:
    """Empty when this event may be scanned with the token, else the reason not."""
    if event_name not in SCANNED_EVENTS:
        return f"event {event_name} is not scanned"
    if (
        actor == DEPENDABOT
        or str(payload.get("sender", {}).get("login", "")) == DEPENDABOT
    ):
        return "Dependabot-triggered runs receive no Actions secrets"
    if event_name == "pull_request":
        pull = payload.get("pull_request") or {}
        head_repo = (pull.get("head") or {}).get("repo") or {}
        if str(head_repo.get("full_name", "")).lower() != repository.lower():
            return "pull request from a fork"
        if str((pull.get("user") or {}).get("login", "")) == DEPENDABOT:
            return "Dependabot-triggered runs receive no Actions secrets"
    return ""


def _logical_lines(text: str) -> list[tuple[str | None, str, str]]:
    """``(key, value, raw)`` per logical line of a ``.properties`` file.

    A physical line ending in an odd number of backslashes continues on the
    next one, so a key and its value are always read and dropped whole. Blank
    and comment lines have no key.
    """
    entries: list[tuple[str | None, str, str]] = []
    physical = text.splitlines()
    index = 0
    while index < len(physical):
        raw = [physical[index]]
        joined = physical[index].lstrip()
        while (len(joined) - len(joined.rstrip("\\"))) % 2 == 1 and index + 1 < len(
            physical
        ):
            index += 1
            raw.append(physical[index])
            joined = joined[:-1] + physical[index].lstrip()
        index += 1
        if not joined or joined.startswith(("#", "!")):
            entries.append((None, "", "\n".join(raw)))
            continue
        match = _PROPERTY_KEY.match(joined)
        key = match.group(0) if match else ""
        value = re.sub(r"^\s*[=:]?\s*", "", joined[len(key) :])
        entries.append((key, value, "\n".join(raw)))
    return entries


def _patterns(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def base_properties(text: str) -> str:
    """The default branch's properties as Core passes them to the scanner.

    Every key Core owns or refuses is dropped. ``sonar.exclusions`` and
    ``sonar.coverage.exclusions`` are rewritten so each starts with the
    root-anchored ``docs/**`` (``Quantum-L9/.github`` ADR-0021: CI omits the
    docs folder organization-wide), followed by the repository's own patterns:
    a repository may add exclusions, never remove ``docs/**``.
    """
    kept: list[str] = []
    exclusions: dict[str, list[str]] = {key: [] for key in EXCLUSION_KEYS}
    for key, value, raw in _logical_lines(text):
        if key in exclusions:
            exclusions[key].extend(_patterns(value))
            continue
        if key is not None and _STRIPPED.fullmatch(key):
            continue
        kept.append(raw)
    for key, patterns in exclusions.items():
        merged = [DOCS_EXCLUSION]
        merged += [p for p in patterns if p not in merged and p.isprintable()]
        kept.append(f"{key}={','.join(dict.fromkeys(merged))}")
    return "\n".join(kept) + "\n"


def coverage_artifact(run_id: str, run_attempt: str, matrix_id: str) -> str:
    """The CORE-COV artifact org-ci.yml's ``coverage_upload`` step names."""
    return f"l9-core-coverage-{run_id}-{run_attempt}-{matrix_id}"


def default_ref(branch: str) -> str:
    """The remote-tracking ref of the default branch the caller fetched.

    The branch name comes from the event payload (``repository.default_branch``),
    never from an argument, and is refused unless it is a plain branch name: no
    option, revision expression, ``:`` path, ``..`` or ``.lock``.
    """
    ref = f"{REMOTE_PREFIX}{branch}"
    if not _DEFAULT_REF.fullmatch(ref) or ".." in branch or branch.endswith(".lock"):
        raise ConfigError(f"default branch {branch!r} is not a plain branch name")
    return ref


def _show(workspace: Path, ref: str, path: str) -> str | None:
    # ref is built by default_ref() and path is one of this module's
    # constants; --end-of-options keeps either from reading as a flag. The
    # workspace is the working directory, never an argument.
    completed = subprocess.run(
        ["git", "show", "--end-of-options", f"{ref}:{path}"],
        cwd=workspace,
        check=False,
        capture_output=True,
        text=True,
    )
    return completed.stdout if completed.returncode == 0 else None


def resolve(
    *,
    workspace: Path,
    event_name: str,
    payload: dict[str, Any],
    actor: str,
    repository: str,
    settings_dir: Path,
) -> dict[str, str]:
    """The step outputs; ``enabled`` is ``true`` only when the scan may run."""
    outputs = {
        "enabled": "false",
        "reason": "",
        "host-url": "",
        "organization": "",
        "project-key": "",
        "quality-gate": "",
        "settings": "",
    }
    branch = str((payload.get("repository") or {}).get("default_branch") or "")
    ref = default_ref(branch)
    text = _show(workspace, ref, CONFIG_PATH)
    if text is None:
        outputs["reason"] = f"not opted in: no {CONFIG_PATH} on the default branch"
        return outputs
    try:
        config = parse_config(text)
    except ConfigError as exc:
        outputs["reason"] = f"opt-in refused: {exc}"
        return outputs
    reason = eligibility(event_name, payload, actor, repository)
    if reason:
        outputs["reason"] = reason
        return outputs
    settings_dir.mkdir(parents=True, exist_ok=True)
    settings = settings_dir / "core-sonar.properties"
    settings.write_text(
        base_properties(_show(workspace, ref, PROPERTIES_PATH) or ""),
        encoding="utf-8",
    )
    outputs.update(
        enabled="true",
        reason="opted in on the default branch",
        **{
            "host-url": config.host_url,
            "organization": config.organization,
            "project-key": config.project_key,
            "quality-gate": config.quality_gate,
            "settings": str(settings),
        },
    )
    return outputs


def main() -> int:
    """Takes no arguments: the checkout is the working directory, the default
    branch comes from the event payload, and the settings file is written only
    under the runner's own temporary directory."""
    runner_temp = os.environ.get("RUNNER_TEMP", "")
    if not runner_temp:
        print("::error title=Core Sonar::RUNNER_TEMP is not set", file=sys.stderr)
        return 2
    settings_dir = Path(runner_temp).resolve() / SETTINGS_DIRNAME
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    payload = (
        json.loads(Path(event_path).read_text(encoding="utf-8")) if event_path else {}
    )
    outputs = resolve(
        workspace=Path.cwd(),
        event_name=os.environ.get("GITHUB_EVENT_NAME", ""),
        payload=payload,
        actor=os.environ.get("GITHUB_ACTOR", ""),
        repository=os.environ.get("GITHUB_REPOSITORY", ""),
        settings_dir=settings_dir,
    )
    print(
        f"Core Sonar: {'scan' if outputs['enabled'] == 'true' else 'no scan'} ({outputs['reason']})"
    )
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as handle:
            for key, value in outputs.items():
                # One line per output: a reason quoting the file cannot inject one.
                handle.write(f"{key}={' '.join(value.split())}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

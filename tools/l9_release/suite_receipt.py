"""Qualify main's own nightly test receipt for an exact release commit.

A release runs the target's make-v1 phases (``build.run_phases``). The
``test`` phase is the target's full suite, which Core's nightly full suite
(``.github/workflows/nightly-full-suite.yml``) already ran on the default
branch and recorded as an Analyze receipt (``l9.core-analyze-receipt/v4``)
with a reuse key (``l9.core-reuse-key/v1``) beside it.

:func:`qualify` finds that receipt for the release commit and decides whether
it proves the ``test`` phase. It never raises: every doubt is a refusal, and a
refused qualification means the build runs every phase, exactly as before.
A qualifying receipt lets the build skip the ``test`` phase only; ``setup``,
``validate`` and ``check`` always run.

A receipt qualifies only when all of these hold:

* it comes from a completed run of ``nightly-full-suite.yml`` in Core, on
  Core's default branch, started by ``schedule`` or ``workflow_dispatch``,
  younger than :data:`MAX_AGE_DAYS`;
* it is that run's leg for this repository
  (``nightly-full-suite-<owner>-<name>``, lowercased), names this repository,
  run id, attempt and matrix id, and validates against Core's own schema;
* its ``tested_revision`` is the release commit, and the reuse key beside it
  names the release commit and its tree, as this checkout computes it;
* the leg ran its tests: the key reused nothing (a skipped leg is never
  evidence), and the receipt's test phase was the full suite, not a scope;
* it is accepted by :func:`accepts`, and every raw report file it names
  matches its recorded sha256.

A repository that runs Core's nightly on itself (AGENTS.md section 113) holds its own
receipts. With a token that reads its runs, :func:`qualify` looks there after Core:
in runs of its :data:`OWN_WORKFLOW` at the release commit itself, where GitHub records a
call of Core's nightly at the Core revision the receipt names. The rest is the same.

The receipt's bytes are hashed and recorded, so the release evidence names
the exact document it relied on.
"""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import pathlib
import re
import subprocess
import tempfile
import sys
import zipfile
from collections.abc import Callable, Mapping
from types import ModuleType
from typing import Any

SCHEMA = "l9.release-test-receipt/v1"
CORE_REPOSITORY = "Quantum-L9/l9-ci-core"
NIGHTLY_WORKFLOW = "nightly-full-suite.yml"
#: The one file through which a repository runs Core's nightly on itself.
OWN_WORKFLOW = "l9-nightly.yml"
NIGHTLY_EVENTS = frozenset({"schedule", "workflow_dispatch"})
MAX_AGE_DAYS = 7
RUNS_PAGE = 100
MAX_CANDIDATES = 10
KEY_SCHEMA = "l9.core-reuse-key/v1"
SHA = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
API_BASE = "https://api.github.com"

_CORE_TOOLS = pathlib.Path(__file__).resolve().parents[1]


class Refused(Exception):
    """This receipt does not prove the test phase."""


def _load(name: str, path: pathlib.Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise Refused(f"{path} is unreadable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as error:  # noqa: BLE001 - any load failure is no reuse
        raise Refused(f"{path.name} failed to load: {error}") from error
    return module


def reuse_module(core_tools: pathlib.Path = _CORE_TOOLS) -> ModuleType:
    """Core's ``tools/receipt_reuse.py``: its bounded GitHub reads, artifact
    reader and pass check, at this engine's own revision."""

    return _load("l9_release_receipt_reuse", core_tools / "receipt_reuse.py")


def matrix_id(repository: str) -> str:
    return "nightly-full-suite-" + repository.replace("/", "-").lower()


def tree_of(workspace: pathlib.Path, commit: str) -> str | None:
    """The tree of ``commit`` in ``workspace``, from git, or None."""

    try:
        completed = subprocess.run(
            [
                "git",
                "-C",
                str(workspace),
                "rev-parse",
                "--verify",
                f"{commit}^{{tree}}",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    tree = completed.stdout.strip()
    return tree if completed.returncode == 0 and SHA.match(tree) else None


def accepts(
    reuse: ModuleType,
    receipt: Mapping[str, Any],
    expected: Mapping[str, Any],
    archive: zipfile.ZipFile,
    validate: Callable[[Any], list[str]],
) -> None:
    """Raise unless the receipt's verdict proves the test phase.

    The one acceptance rule, kept in one place: a valid receipt naming
    ``expected`` whose raw report files match their digests and whose
    repository verification ran to ``pass``, with either

    * verdict ``pass`` (``receipt_reuse.check_pass``), or
    * verdict ``incomplete`` whose whole shortfall is declared: every
      obligation but ``collection_complete`` satisfied, the measured phase ran
      every collected test, and every missing test falls under a declared
      exclusion in the bound expected-tests record. This is exactly what
      ``analyze_receipt.enforce`` lets stand green in the nightly
      (``_declared_shortfall``), so the release reuses no less than the
      nightly accepted (L-2, CTO directive).

    ``fail``, ``cancelled``, ``unknown``, ``not_applicable``, a skipped
    verification and an undeclared shortfall are refused.
    """

    try:
        reuse.check_pass(receipt, expected, archive, validate)
        return
    except reuse.ReuseRefused as error:
        verdict = receipt.get("verdict")
        if not isinstance(verdict, dict) or verdict.get("result") != "incomplete":
            raise Refused(str(error)) from error
    _accept_declared_shortfall(reuse, receipt, expected, archive, validate)


def analyze_module(core_tools: pathlib.Path = _CORE_TOOLS) -> ModuleType:
    """Core's ``tools/analyze_receipt.py`` at this engine's own revision."""

    return _load("l9_release_analyze_receipt", core_tools / "analyze_receipt.py")


def _accept_declared_shortfall(
    reuse: ModuleType,
    receipt: Mapping[str, Any],
    expected: Mapping[str, Any],
    archive: zipfile.ZipFile,
    validate: Callable[[Any], list[str]],
) -> None:
    """Raise unless an ``incomplete`` receipt's shortfall is wholly declared."""

    problems = validate(receipt)
    if problems:
        raise Refused("the receipt is invalid: " + "; ".join(problems[:3]))
    for field, value in expected.items():
        if receipt.get(field) != value:
            raise Refused(f"receipt {field} {receipt.get(field)!r} is not {value!r}")
    verdict = receipt["verdict"]
    if verdict.get("repository_verification") != "pass":
        raise Refused("the source run did not run repository verification to pass")
    if verdict.get("verification_outcome") == "skipped":
        raise Refused("the source run skipped verification")
    try:
        reuse._check_raw_report(receipt.get("raw_report"), archive)
    except reuse.ReuseRefused as error:
        raise Refused(str(error)) from error
    analyze = analyze_module()
    with tempfile.TemporaryDirectory(prefix="l9-release-receipt-") as raw:
        directory = pathlib.Path(raw)
        try:
            data = archive.read(analyze.EXPECTED_FILE)
        except KeyError:
            raise Refused(
                f"the incomplete receipt's archive holds no {analyze.EXPECTED_FILE}"
            ) from None
        (directory / analyze.EXPECTED_FILE).write_bytes(data)
        try:
            shortfall = analyze._declared_shortfall(dict(receipt), directory)
        except (KeyError, TypeError, ValueError) as error:
            raise Refused(f"the incomplete receipt is malformed: {error!r}") from error
    if shortfall:
        raise Refused("receipt incomplete: " + "; ".join(shortfall[:3]))


def _timestamp(value: Any) -> datetime.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else None


def candidates(
    runs: Any,
    default_branch: str,
    now: datetime.datetime,
    workflow: str = NIGHTLY_WORKFLOW,
) -> list[Mapping[str, Any]]:
    """Nightly runs that may hold the evidence, newest first."""

    oldest = now - datetime.timedelta(days=MAX_AGE_DAYS)
    chosen: list[Mapping[str, Any]] = []
    for run in runs if isinstance(runs, list) else []:
        if not isinstance(run, dict):
            continue
        stamp = _timestamp(run.get("created_at"))
        if (
            stamp is not None
            and stamp >= oldest
            and run.get("status") == "completed"
            and run.get("event") in NIGHTLY_EVENTS
            and run.get("path") == f".github/workflows/{workflow}"
            # Only a run GitHub records on the host's default branch: a dispatch on
            # any other branch runs the same path with other code.
            and run.get("head_branch") == default_branch
        ):
            chosen.append(run)
    chosen.sort(key=lambda run: str(run.get("created_at", "")), reverse=True)
    return chosen[:MAX_CANDIDATES]


def check_key(key: Mapping[str, Any], repository: str, commit: str, tree: str) -> None:
    """Raise unless the reuse key beside the receipt names this commit and
    tree, and the leg ran its tests rather than reusing another run's."""

    if key.get("schema") != KEY_SCHEMA:
        raise Refused(f"the reuse key schema is not {KEY_SCHEMA}")
    if key.get("reused_from") is not None:
        raise Refused("the leg skipped verification and reused another run")
    for field, value in (
        ("repository", repository),
        ("tested_revision", commit),
        ("tree", tree),
    ):
        if key.get(field) != value:
            raise Refused(f"reuse key {field} {key.get(field)!r} is not {value!r}")


def _leg(
    reuse: ModuleType,
    api: Any,
    core: str,
    run: Mapping[str, Any],
    repository: str,
    commit: str,
    tree: str,
    validate: Callable[[Any], list[str]],
) -> dict[str, Any]:
    leg = matrix_id(repository)
    try:
        archive, receipt_bytes, receipt = reuse._receipt_archive(api, core, run, leg)
        key = reuse._json_object(reuse._member(archive, reuse.KEY_FILE), reuse.KEY_FILE)
        scope = reuse._scope_rule(archive, receipt)
    except reuse.ReuseRefused as error:
        raise Refused(str(error)) from error
    expected = {
        "repository": repository,
        "run_id": run.get("id"),
        "run_attempt": run.get("run_attempt"),
        "matrix_id": leg,
        "tested_revision": commit,
    }
    accepts(reuse, receipt, expected, archive, validate)
    if core.lower() != CORE_REPOSITORY.lower():
        _check_own_run(reuse, run, core, commit, receipt)
    check_key(key, repository, commit, tree)
    if scope != "full":
        raise Refused("the leg's test phase ran a scope, not the full suite")
    verdict = receipt.get("verdict")
    return {
        "run_id": run.get("id"),
        "run_attempt": run.get("run_attempt"),
        "run_url": run.get("html_url"),
        "run_event": run.get("event"),
        "run_created_at": run.get("created_at"),
        "matrix_id": leg,
        "commit": commit,
        "tree": tree,
        "verdict": verdict.get("result") if isinstance(verdict, dict) else None,
        "receipt_sha256": hashlib.sha256(receipt_bytes).hexdigest(),
    }


def _check_own_run(
    reuse: ModuleType,
    run: Mapping[str, Any],
    host: str,
    commit: str,
    receipt: Mapping[str, Any],
) -> None:
    """Raise unless GitHub's record of the target's own run proves Core ran it here."""

    if run.get("head_sha") != commit:
        raise Refused("the repository's own run is not at the release commit")
    recorded = reuse.recorded_core(run, host)
    if recorded is None or receipt.get("core_sha") != recorded:
        raise Refused(
            "the run does not record a call of Core's nightly at the Core revision "
            "the receipt names"
        )


def _input_refusal(repository: str, commit: str) -> str | None:
    """Why the inputs name nothing to qualify, or None."""

    if not REPOSITORY.match(repository or ""):
        return "the repository is not owner/name"
    if not SHA.match(commit or ""):
        return "the commit is not a full lowercase revision"
    return None


def _nightly_runs(api: Any, core: str, workflow: str) -> tuple[str, Any]:
    """The host's default branch and its completed nightly runs, or raise."""

    described = api.json(f"repos/{core}")
    branch = described.get("default_branch") if isinstance(described, dict) else None
    if not isinstance(branch, str) or not branch:
        raise Refused(f"{core}'s default branch could not be read")
    listing = api.json(
        f"repos/{core}/actions/workflows/{workflow}/runs"
        f"?status=completed&per_page={RUNS_PAGE}"
    )
    return branch, listing.get("workflow_runs") if isinstance(listing, dict) else None


def qualify(
    workspace: pathlib.Path,
    repository: str,
    commit: str,
    api: Any,
    reuse: ModuleType | None = None,
    validate: Callable[[Any], list[str]] | None = None,
    core: str = CORE_REPOSITORY,
    now: datetime.datetime | None = None,
    own_api: Any = None,
) -> dict[str, Any]:
    """The qualification record for ``commit``; never raises.

    ``qualified`` is true only when one nightly leg receipt proves the test
    phase; ``receipt`` then names it. Every run examined and refused is listed
    with its reason. ``own_api`` reads the repository's own runs; without it only
    Core's are read."""

    record: dict[str, Any] = {
        "schema": SCHEMA,
        "qualified": False,
        "reason": "",
        "repository": repository,
        "commit": commit,
        "tree": None,
        "receipt": None,
        "refused": [],
    }
    refusal = _input_refusal(repository, commit)
    tree = None if refusal else tree_of(workspace, commit)
    if tree is None:
        record["reason"] = refusal or f"the tree of {commit} could not be read"
        return record
    record["tree"] = tree
    if api is None:
        record["reason"] = "no GitHub token to read Core's nightly receipts"
        return record
    try:
        reuse = reuse or reuse_module()
        validate = validate or reuse.load_validator(_CORE_TOOLS.parent)
    except Exception as error:  # noqa: BLE001 - any load failure is no reuse
        record["reason"] = f"Core's receipt reader could not be loaded: {error}"
        return record
    moment = now or datetime.datetime.now(datetime.timezone.utc)
    sources = [(api, core, NIGHTLY_WORKFLOW)]
    if own_api is not None:
        sources.append((own_api, repository, OWN_WORKFLOW))
    unread = []
    for reader, host, workflow in sources:
        try:
            branch, runs = _nightly_runs(reader, host, workflow)
        except Exception as error:  # noqa: BLE001 - any read failure is no reuse
            unread.append(f"{host}'s nightly runs could not be read: {error}")
            continue
        for run in candidates(runs, branch, moment, workflow):
            try:
                record["receipt"] = _leg(
                    reuse, reader, host, run, repository, commit, tree, validate
                )
            except Exception as error:  # noqa: BLE001 - any doubt refuses this run
                record["refused"].append(
                    {"run_id": run.get("id"), "reason": str(error)}
                )
                continue
            record["qualified"] = True
            record["reason"] = (
                f"nightly run {run.get('id')} attempt {run.get('run_attempt')} "
                f"passed the full suite at {commit}"
            )
            return record
    record["reason"] = "; ".join(
        [
            f"no nightly run of the last {MAX_AGE_DAYS} days proves the full suite "
            f"at {commit}",
            *unread,
        ]
    )
    return record


def api_from_token(token: str, reuse: ModuleType | None = None) -> Any:
    """Core's bounded read-only GitHub client, or None without a token."""

    if not token:
        return None
    try:
        module = reuse or reuse_module()
    except Refused:
        return None
    return module.Api(API_BASE, token)

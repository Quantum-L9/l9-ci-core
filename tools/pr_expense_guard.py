#!/usr/bin/env python3
"""Static pull-request expense judge for the trusted required workflow.

This module is Core runtime code. It does not admit organization policy and
it does not decide that a suite passed. ``receipt`` is always ``static``:
a fixture or a green judge is not a hosted test receipt.

The judge reads the proposed revision. A diff that only touches workflow
files is not an exemption. It follows Make, pre-commit, and literal nested
scripts; a comment that mentions pytest is not an edge. The make phase the
required workflow runs is always in scope when a Makefile is present, even
when no consumer workflow names it: ``test`` under make-v1, ``test-fast``
under make-v2 (``.l9/repo-workflow.json`` ``facade``). make-v2's ``test`` is
the whole suite and the required workflow does not run it on a judged event.

A ``bash -c "$VAR"`` install command is not a nested script. An unresolved
literal script path, or a pytest/unittest/make selection whose arguments are
not literals, blocks as ``UNKNOWN_SCRIPT``.

Budgeted full suite. A repository whose contract declares
``pr_test_budget_seconds`` (an integer from 1 to
``PR_TEST_BUDGET_CEILING_SECONDS``) states that its required make phase is a
cheap whole suite, and the required workflow runs that phase under the budget
as a timeout. The findings the phase itself produces are then replaced by one
passing ``BUDGETED_FULL`` naming the phase and the budget. Nothing else
changes: workflow and pre-commit findings, a Makefile or contract the judge
cannot read, and a ``test-fast`` phase make-v2 does not define keep their
verdicts, and every failing status outranks ``BUDGETED_FULL``. An invalid
budget is ``UNKNOWN_SCRIPT`` naming the value. With no field the judge's
output is unchanged.

Scoped repositories (CI-LAT-2, CTO answer A-CL-004). The budget's meaning is
keyed on the repository's mode in Core's ``.l9/pr-test-scope.json`` (read
beside this module; the repository is ``GITHUB_REPOSITORY``). ``off``,
``shadow`` and an unlisted repository keep the meaning above. In a repository
Core has ``on``, the required workflow bounds only a scoped run by the budget
and runs every full selection without it, so the budget waives nothing: the
phase is judged exactly as with no field. A policy the judge cannot read
waives nothing either.

Core-scoped phase (CI-TEST-SCOPE). On a ``pull_request`` of a repository Core
has ``on`` (its own entry, or the policy's ``default_mode``) with an
``l9.repo-execution/v2`` contract, Core scopes the required phase's pytest to
the affected tests, so a whole-tree pytest selection there is ``BOUNDED``. The
same selection is still refused anywhere Core does not scope it: a merge
group, a push, ``shadow`` or ``off``, and a consumer workflow's own step.

Another repository's script (EXTERNAL-CHECKOUT). A workflow step may run a
script from a repository the same job checks out beside, or instead of, this
one. That file is not in the revision and is not unknown: the job names the
repository it comes from. It is reported as ``EXTERNAL_CHECKOUT`` naming that
repository, is never read, and is neither a finding against this repository nor
a test selection for it, as a reusable workflow of another repository already
is. A script under a checkout of *this* repository is judged as the file it is.
``_Checkouts`` states what counts as proof; without it the script stays
``UNKNOWN_SCRIPT``.

Generated site (``docs/generated-site.md``). A repository that holds only
compiled website output has no test to select. Where the generator's manifest
claims that and ``generated_site.py`` (read beside this module) proves it on the
committed tree, the judgement that would be ``ZERO_TESTS`` is ``GENERATED_SITE``.
It replaces that status alone: every finding against a workflow or a script
keeps its verdict. A claim the tree does not support is
``GENERATED_SITE_REFUSED``. A repository without that manifest, with an
execution contract, or with tests is judged as if the class did not exist.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import posixpath
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import ModuleType

JUDGED_EVENTS = frozenset(
    {"pull_request", "pull_request_target", "merge_group", "merge", "push"}
)
PR_EVENTS = frozenset({"pull_request", "pull_request_target", "merge_group", "merge"})
# Mirrors tools/l9_repo/contract.py, which defines the ceiling: this module
# runs standalone (`python3 -I`) and imports nothing from Core. A test binds
# the two values.
PR_TEST_BUDGET_CEILING_SECONDS = 120
_BUDGET_KEY = "pr_test_budget_seconds"
# CI-LAT-2: Core's pull-request scope policy, beside this module in the Core
# checkout the required workflow runs it from.
SCOPE_POLICY = Path(__file__).resolve().parents[1] / ".l9" / "pr-test-scope.json"
_SCOPE_SCHEMA = "l9.pr-test-scope/v1"
_SCOPE_MODES = frozenset({"off", "shadow", "on"})
#: The generated-site class (``generated_site.py`` states the same two names).
_GENERATED_SITE = "GENERATED_SITE"
_GENERATED_SITE_REFUSED = "GENERATED_SITE_REFUSED"
_SITE_MANIFEST = Path(".l9/generated-manifest.json")
_PASSING = frozenset(
    {"BOUNDED_FAST", "NOT_APPLICABLE", "BUDGETED_FULL", _GENERATED_SITE}
)
#: The finding of a make test phase the required workflow does not run on the
#: event (TEST-NIGHTLY); never a failing status.
_NIGHTLY = "TEST_PHASE_NIGHTLY"
#: The finding of a script a job runs from its checkout of another repository.
#: Never a failing status, and never a selection of this repository's tests.
_EXTERNAL = "EXTERNAL_CHECKOUT"
_PYTEST_COMMANDS = frozenset({"pytest", "py.test"})
# How the judge words code that leaves the revision ("escapes", always kept
# under a budget) and a node script or vitest config it cannot find there
# ("is not in", kept under a budget only when the path provably leaves it).
_ESCAPES = "escapes the revision"
_NOT_IN_REVISION = "is not in the revision"
# The one contract a budget is enforced for (run-repository-verification
# times the phase only for it); a budget in any other document is ignored.
_V2_SCHEMA = "l9.repo-execution/v2"
_FULL_ROOTS = frozenset({"", ".", "tests", "test"})
_STATUS_ORDER = (
    "FULL_PYTEST",
    "FULL_NODE_SUITE",
    "REPO_TEST_FULL",
    "PRE_COMMIT_PYTEST",
    "SONAR_PYTEST",
    "UNKNOWN_SCRIPT",
    "SKIPPED_REQUIRED",
    "ZERO_TESTS",
)
_PYTEST_VALUE = frozenset(
    {
        "-k",
        "-m",
        "-n",
        "--numprocesses",
        "-c",
        "--confcutdir",
        "-p",
        "--override-ini",
        "-o",
        "--tb",
        "--maxfail",
        "--cov",
        "--cov-report",
        "--cov-fail-under",
        "--cov-context",
        "--cov-config",
        "--rootdir",
        "--junitxml",
        "--html",
        "--json-report",
        "-W",
        "--ignore",
        "--ignore-glob",
        "--deselect",
        "--timeout",
        "-r",
        "--durations",
    }
)
_PYTEST_FLAGS = frozenset(
    {
        "-q",
        "-qq",
        "-v",
        "-vv",
        "-vvv",
        "-x",
        "-s",
        "--ff",
        "--lf",
        "--sw",
        "--disable-warnings",
        "--collect-only",
        "-ra",
        "--strict-markers",
        "--strict-config",
        # pytest-cov switches: they change what is measured, never what runs.
        "--cov-branch",
        "--cov-append",
        "--cov-reset",
        "--no-cov",
        "--no-cov-on-fail",
    }
)
_UNITTEST_FLAGS = frozenset(
    {"-v", "--verbose", "-q", "--quiet", "-b", "--buffer", "-f", "--failfast"}
)


class GuardParseError(ValueError):
    """A workflow, hook, or makefile could not be read far enough to judge."""


@dataclass(frozen=True)
class GuardDecision:
    status: str
    exit_code: int
    heavy: bool
    suite_pass: bool
    selected_suite: str
    receipt: str
    findings: tuple[str, ...]
    changed_files: tuple[str, ...]
    # DEEP-GUARD: each declared changed-file selection, as the line the job
    # summary prints. Empty unless a workflow step declares one.
    declarations: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Hit:
    code: str
    detail: str
    # The protocol's selected_suite for a passing hit (BUDGETED_FULL).
    selection: str = ""
    # DEEP-GUARD: a declared changed-file selection,
    # (where, directory, exclude globs, full-on globs).
    declared: tuple[str, str, tuple[str, ...], tuple[str, ...]] | None = None


@dataclass
class _Target:
    deps: list[str]
    recipe: list[str]


def protocol(decision: GuardDecision) -> str:
    heavy = "true" if decision.heavy else "false"
    suite_pass = "true" if decision.suite_pass else "false"
    return (
        f"{decision.status}\n"
        f"heavy={heavy}\n"
        f"suite_pass={suite_pass}\n"
        f"selected_suite={decision.selected_suite}\n"
        f"receipt={decision.receipt}\n"
    )


def _decide(
    status: str,
    findings: Sequence[_Hit] = (),
    *,
    selected: str = "none",
    changed: Sequence[str] = (),
) -> GuardDecision:
    passed = status in _PASSING
    return GuardDecision(
        status=status,
        exit_code=0 if passed else 1,
        heavy=False,
        suite_pass=False,
        selected_suite=(
            selected if status in {"BOUNDED_FAST", "BUDGETED_FULL"} else "none"
        ),
        receipt="static",
        findings=tuple(f"{hit.code} {hit.detail}" for hit in findings),
        changed_files=tuple(changed),
    )


def judge(
    root: Path,
    *,
    event: str,
    scope_resolved: bool,
    changed_files: Sequence[str] = (),
) -> GuardDecision:
    """Judge one revision.

    ``changed_files`` is evidence of what the diff named. It never exempts a
    workflow-only change and it is never replaced with ``.`` or ``tests/``.
    """

    changed = tuple(changed_files)
    if event not in JUDGED_EVENTS:
        return _decide("NOT_APPLICABLE", changed=changed)
    if not scope_resolved:
        return _decide(
            "PR_SCOPE_UNKNOWN",
            (_Hit("PR_SCOPE_UNKNOWN", "changed files are unresolved"),),
            changed=changed,
        )
    try:
        hits = _collect(root, event)
    except GuardParseError as error:
        return _decide(
            "UNKNOWN_SCRIPT",
            (_Hit("UNKNOWN_SCRIPT", str(error)),),
            changed=changed,
        )
    decision = _site_verdict(root, _verdict(hits, changed))
    declarations = tuple(
        declare_selection(root, hit.declared, changed)
        for hit in hits
        if hit.declared is not None
    )
    if declarations:
        decision = replace(decision, declarations=declarations)
    return decision


# --- DEEP-GUARD: a declared changed-file selection ---------------------------
#
# A pull-request workflow step may run the test files a change touches rather
# than a fixed list. It declares that in its own env, and the judge then says so
# in the job summary instead of reading the literal directory as full coverage:
#
#   L9_PR_SELECTION: changed-files              (the only accepted value)
#   L9_PR_SELECTION_EXCLUDE: "<glob> ..."        (optional: never selected)
#   L9_PR_SELECTION_FULL_ON: "<glob> ..."        (optional: these select all)
#
# The step must run pytest on exactly one literal directory below the full
# roots; anything else is UNKNOWN_SCRIPT. The verdict stays BOUNDED, as for any
# literal directory: the declaration narrows what is claimed, never widens it.
# The consumer computes the same selection from the same three values.
SELECTION_ENV = "L9_PR_SELECTION"
SELECTION_EXCLUDE_ENV = "L9_PR_SELECTION_EXCLUDE"
SELECTION_FULL_ON_ENV = "L9_PR_SELECTION_FULL_ON"
SELECTION_VALUE = "changed-files"
DEEP_NOT_RUN = "deep suite not run: this is a changed-file selection, not full coverage"


def _glob_match(path: str, pattern: str) -> bool:
    """``*`` within a segment, ``**`` across segments, ``?`` one character."""

    regex = ""
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            regex += "(?:.*/)?"
            index += 3
        elif pattern.startswith("**", index):
            regex += ".*"
            index += 2
        elif pattern[index] == "*":
            regex += "[^/]*"
            index += 1
        elif pattern[index] == "?":
            regex += "[^/]"
            index += 1
        else:
            regex += re.escape(pattern[index])
            index += 1
    return re.fullmatch(regex, path) is not None


def _declared_globs(value: object, name: str) -> tuple[str, ...]:
    globs = tuple(str(value or "").split())
    for glob in globs:
        if glob.startswith("/") or ".." in glob.split("/") or "$" in glob:
            raise GuardParseError(
                f"{name} glob {glob!r} is not a literal relative glob"
            )
    return globs


def _step_declaration(
    step: Mapping[str, object], step_hits: Sequence[_Hit], where: str
) -> list[_Hit]:
    """The step's hits, with a declared selection attached or refused."""

    env = step.get("env")
    if not isinstance(env, Mapping) or SELECTION_ENV not in env:
        for name in (SELECTION_EXCLUDE_ENV, SELECTION_FULL_ON_ENV):
            if isinstance(env, Mapping) and name in env:
                return [
                    _Hit("UNKNOWN_SCRIPT", f"{where}: {name} without {SELECTION_ENV}")
                ]
        return list(step_hits)
    if str(env.get(SELECTION_ENV, "")).strip() != SELECTION_VALUE:
        return [
            _Hit(
                "UNKNOWN_SCRIPT",
                f"{where}: {SELECTION_ENV} must be {SELECTION_VALUE!r}",
            )
        ]
    bounded = [hit for hit in step_hits if hit.code == "BOUNDED"]
    directory = bounded[0].detail.strip().rstrip("/") if len(bounded) == 1 else ""
    if (
        len(step_hits) != 1
        or len(bounded) != 1
        or not directory
        or " " in directory
        or directory.endswith(".py")
    ):
        return [
            _Hit(
                "UNKNOWN_SCRIPT",
                f"{where}: a {SELECTION_VALUE} selection runs pytest on one literal directory",
            )
        ]
    if directory.startswith("./"):
        directory = directory[2:]
    declared = (
        where,
        directory,
        _declared_globs(env.get(SELECTION_EXCLUDE_ENV), SELECTION_EXCLUDE_ENV),
        _declared_globs(env.get(SELECTION_FULL_ON_ENV), SELECTION_FULL_ON_ENV),
    )
    return [replace(bounded[0], declared=declared)]


def _shown(path: str) -> str:
    """``path`` for a summary line: verbatim, or ``repr`` if it cannot be one line.

    The changed paths are verbatim (``git diff -z``), so one may hold a newline,
    a carriage return or another control character. Interpolated as is, it would
    add lines of its own to the job summary and the log. Such a path renders as
    its Python ``repr`` (quoted, every control character and backslash escaped),
    which is one line and never mistaken for a verbatim path; every other path
    renders byte-identically. Presentation only: selection never sees this.
    """

    return path if path.isprintable() else repr(path)


def changed_selection(
    root: Path,
    directory: str,
    exclude: Sequence[str],
    full_on: Sequence[str],
    changed: Sequence[str],
) -> tuple[str, tuple[str, ...], tuple[str, ...], str]:
    """(mode, selected, deleted, reason) for one declared selection.

    ``mode`` is ``changed`` or ``full``. A changed non-test file under the
    directory (a conftest, a helper) or a path matching ``full_on`` selects every
    test file under it, so a shared fixture never runs with nothing.
    """

    prefix = directory.rstrip("/") + "/"

    def is_test(path: str) -> bool:
        name = path.rsplit("/", 1)[-1]
        return name.startswith("test_") and name.endswith(".py")

    def excluded(path: str) -> bool:
        return any(_glob_match(path, glob) for glob in exclude)

    for path in changed:
        if any(_glob_match(path, glob) for glob in full_on):
            reason = f"{_shown(path)} matches {SELECTION_FULL_ON_ENV}"
            break
        if path.startswith(prefix) and not is_test(path) and not excluded(path):
            reason = f"{_shown(path)} is not a test file under {_shown(directory)}"
            break
    else:
        reason = ""
    if reason:
        base = root / directory
        everything = (
            sorted(
                path.relative_to(root).as_posix()
                for path in base.rglob("test_*.py")
                if path.is_file()
            )
            if base.is_dir()
            else []
        )
        return "full", tuple(p for p in everything if not excluded(p)), (), reason
    selected: list[str] = []
    deleted: list[str] = []
    for path in sorted(set(changed)):
        if not path.startswith(prefix) or not is_test(path) or excluded(path):
            continue
        (selected if (root / path).is_file() else deleted).append(path)
    return "changed", tuple(selected), tuple(deleted), ""


def declare_selection(
    root: Path,
    declared: tuple[str, str, tuple[str, ...], tuple[str, ...]],
    changed: Sequence[str],
) -> str:
    """The job-summary line for one declared selection: exact, never full coverage."""

    where, directory, exclude, full_on = declared
    mode, selected, deleted, reason = changed_selection(
        root, directory, exclude, full_on, changed
    )
    files = ", ".join(f"`{_shown(path)}`" for path in selected) or "none"
    line = (
        f"- Pull-request test selection (declared, `{_shown(where)}`): "
        f"{mode} under `{_shown(directory)}`: {len(selected)} file(s): {files}"
    )
    if reason:
        line += f"; full set because {reason}"
    if deleted:
        line += "; deleted, not run: " + ", ".join(
            f"`{_shown(path)}`" for path in deleted
        )
    return line + f"; {DEEP_NOT_RUN}"


def _verdict(hits: Sequence[_Hit], changed: Sequence[str]) -> GuardDecision:
    """The decision for a complete set of hits: any failing status first."""

    codes = {hit.code for hit in hits}
    if "BOUNDED" in codes or _NIGHTLY in codes:
        codes.discard("SKIPPED_REQUIRED")
        codes.discard("ZERO_TESTS")
    for status in _STATUS_ORDER:
        if status in codes:
            return _decide(status, hits, changed=changed)
    budgeted = [hit for hit in hits if hit.code == "BUDGETED_FULL"]
    if budgeted:
        return _decide(
            "BUDGETED_FULL",
            hits,
            selected=budgeted[0].selection,
            changed=changed,
        )
    bounded = [hit for hit in hits if hit.code == "BOUNDED"]
    if not bounded and _NIGHTLY in codes:
        return _decide("NOT_APPLICABLE", hits, changed=changed)
    if bounded:
        return _decide(
            "BOUNDED_FAST",
            hits,
            selected=f"bounded:{len(bounded)}",
            changed=changed,
        )
    return _decide(
        "ZERO_TESTS",
        (_Hit("ZERO_TESTS", "no bounded nonempty fast selection"),),
        changed=changed,
    )


def _generated_site() -> ModuleType:
    """``tools/generated_site.py`` of this module's own Core checkout, by path:
    the judge runs standalone and takes nothing from ``sys.path``."""

    path = Path(__file__).resolve().with_name("generated_site.py")
    spec = importlib.util.spec_from_file_location("l9_generated_site", path)
    if spec is None or spec.loader is None:  # pragma: no cover - a broken checkout
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _site_verdict(root: Path, decision: GuardDecision) -> GuardDecision:
    """``decision``, unless the repository claims to be a generated site.

    Only a repository that carries the generator's manifest is looked at. The
    class admits exactly one status, ``ZERO_TESTS``; a claim the committed tree
    does not support fails whatever the rest of the judgement was.
    """

    manifest = root / _SITE_MANIFEST
    if not manifest.exists() and not manifest.is_symlink():
        return decision
    site = _generated_site()
    outcome = site.inspect(root)
    if outcome.state == site.REFUSED:
        return _decide(
            _GENERATED_SITE_REFUSED,
            [_Hit(_GENERATED_SITE_REFUSED, reason) for reason in outcome.reasons],
            changed=decision.changed_files,
        )
    if decision.status != "ZERO_TESTS":
        return decision
    if outcome.state == site.VERIFIED:
        return _decide(
            _GENERATED_SITE,
            (
                _Hit(
                    _GENERATED_SITE,
                    f"only generated output, {outcome.files} files as published, "
                    "and no test (docs/generated-site.md)",
                ),
            ),
            changed=decision.changed_files,
        )
    if outcome.state == site.HAS_TESTS:
        notes = tuple(
            f"not a generated site, so judged as any repository: {reason}"
            for reason in outcome.reasons
        )
        return replace(decision, findings=(*decision.findings, *notes))
    return decision


def _collect(root: Path, event: str) -> list[_Hit]:
    hits: list[_Hit] = []
    _walk_make_test(root, hits, event)
    _walk_pre_commit(root, hits)
    workflows = _workflow_paths(root)
    # promotion-canary.yml is the render of org-ci.yml and central-semgrep.yml,
    # which are walked themselves. The render also runs a provisioner it
    # downloaded under runner.temp; that path is not a test selection.
    relevant = [
        path
        for path in workflows
        if path.name != "promotion-canary.yml" and _workflow_relevant(root, path, event)
    ]
    seen: set[Path] = set()
    for path in relevant:
        _walk_workflow(root, path, event, hits, seen, inherited=True)
    # The log prints the first findings only; what decides the verdict comes first.
    return sorted(hits, key=lambda hit: hit.code == _EXTERNAL)


def _workflow_paths(root: Path) -> list[Path]:
    directory = root / ".github" / "workflows"
    if not directory.is_dir():
        return []
    found = [
        path
        for pattern in ("*.yml", "*.yaml")
        for path in directory.glob(pattern)
        if path.is_file()
    ]
    return sorted(found)


def _workflow_relevant(root: Path, path: Path, event: str) -> bool:
    document = _load_workflow(path)
    return _document_relevant(document, event)


def _document_relevant(document: Mapping[str, object], event: str) -> bool:
    events = _active_events(document)
    if event in PR_EVENTS:
        return "pull_request" in events
    if event == "push":
        return "push" in events
    return False


def _active_events(document: Mapping[str, object]) -> set[str]:
    triggers = document.get("on")
    names: set[str] = set()
    if isinstance(triggers, str):
        names.add(triggers)
        return _filter_push(names, None)
    if isinstance(triggers, list):
        for item in triggers:
            if isinstance(item, str):
                names.add(item)
        return _filter_push(names, None)
    if isinstance(triggers, dict):
        names.update(str(key) for key in triggers)
        return _filter_push(names, triggers.get("push"))
    return set()


def _filter_push(names: set[str], push: object) -> set[str]:
    if "pull_request" in names or "pull_request_target" in names:
        names.add("pull_request")
    if "push" not in names:
        return names
    if isinstance(push, dict) and "tags" in push and "branches" not in push:
        names.discard("push")
    return names


def _load_workflow(path: Path) -> Mapping[str, object]:
    document = loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise GuardParseError(f"{path} is not a workflow mapping")
    return document


def _walk_workflow(
    root: Path,
    path: Path,
    event: str,
    hits: list[_Hit],
    seen: set[Path],
    *,
    inherited: bool,
) -> None:
    resolved = path.resolve()
    if resolved in seen:
        return
    seen.add(resolved)
    document = _load_workflow(path)
    if not inherited and not _document_relevant(document, event):
        return
    jobs = document.get("jobs")
    if not isinstance(jobs, dict):
        return
    workflow_name = str(document.get("name", path.name))
    judge_events = _judge_events(event)
    workflow_workdir = _nested_workdir(document.get("defaults"))
    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            raise GuardParseError(f"{path} job {job_id} is not a mapping")
        job = _with_workflow_workdir(job, workflow_workdir)
        _walk_job(
            root,
            path,
            str(job_id),
            job,
            judge_events,
            workflow_name,
            hits,
            seen,
            event,
        )


def _judge_events(event: str) -> set[str]:
    if event in PR_EVENTS:
        return {"pull_request"}
    if event == "push":
        return {"push"}
    return set()


def _walk_job(
    root: Path,
    workflow: Path,
    job_id: str,
    job: Mapping[str, object],
    events: set[str],
    workflow_name: str,
    hits: list[_Hit],
    seen: set[Path],
    event: str,
) -> None:
    job_name = str(job.get("name", job_id))
    sonar = _sonarish(workflow_name) or _sonarish(job_id) or _sonarish(job_name)
    raw_if = _text(job.get("if"))
    uses = job.get("uses")
    if isinstance(uses, str) and uses.strip():
        _walk_job_uses(root, uses.strip(), event, hits, seen)
        return
    if _definitely_false(raw_if):
        if _job_names_tests(job_name, job):
            hits.append(_Hit("SKIPPED_REQUIRED", f"{workflow.name}:{job_id}"))
        return
    if not _holds(raw_if, events):
        return
    steps = job.get("steps")
    if steps is None:
        return
    if not isinstance(steps, list):
        raise GuardParseError(f"{workflow} steps are not a list")
    skipped_test = False
    checkout_paths: set[str] = set()
    checkouts = _Checkouts()
    pins_allowed = _job_allows_pins(job, steps)
    earlier_inert = True
    for step in steps:
        if not isinstance(step, dict):
            raise GuardParseError(f"{workflow} has a step that is not a mapping")
        # A step pins only when every earlier step (run or not) is checkout or
        # an inert script: a script it runs could leave a writer behind.
        step_pins = pins_allowed and earlier_inert
        earlier_inert = earlier_inert and _step_is_inert(step)
        checkout_path = _own_checkout_path(step)
        if checkout_path:
            checkout_paths.add(checkout_path)
        checkouts.observe(step)
        step_if = _text(step.get("if"))
        step_name = str(step.get("name", ""))
        step_sonar = (
            sonar or _sonarish(step_name) or _sonarish(str(step.get("uses", "")))
        )
        if _definitely_false(step_if) and _step_names_tests(step):
            skipped_test = True
            continue
        if not _holds(step_if, events):
            continue
        run = step.get("run")
        if isinstance(run, str):
            directory = _under_checkout(_workdir(step, job), checkout_paths)
            step_hits: list[_Hit] = []
            _scan_shell(
                root,
                run,
                step_hits,
                via="sonar" if step_sonar else "workflow",
                directory=directory,
                depth=0,
                seen=set(),
                pins_allowed=step_pins,
                workspace=checkouts.workspace(step, job),
            )
            for hit in _step_declaration(
                step, step_hits, f"{workflow.name}:{job_id}:{step_name or 'step'}"
            ):
                # A harness run in ten steps is one fact, reported once.
                if hit.code != _EXTERNAL or hit not in hits:
                    hits.append(hit)
    if skipped_test and not any(hit.code == "BOUNDED" for hit in hits):
        reachable_bad = any(hit.code in _STATUS_ORDER[:5] for hit in hits)
        if not reachable_bad:
            hits.append(_Hit("SKIPPED_REQUIRED", f"{workflow.name}:{job_id}"))


def _walk_job_uses(
    root: Path,
    uses: str,
    event: str,
    hits: list[_Hit],
    seen: set[Path],
) -> None:
    if _other_repository_workflow(uses):
        return
    local = _local_workflow(uses)
    if local is None:
        hits.append(_Hit("UNKNOWN_SCRIPT", f"unreadable reusable workflow {uses}"))
        return
    path = root / local
    if not path.is_file():
        # A self-reference whose file is not in this checkout is not this
        # tree's tests; a `./` reference whose file is missing is an error.
        if not uses.startswith("./"):
            return
        hits.append(_Hit("UNKNOWN_SCRIPT", f"missing reusable workflow {local}"))
        return
    _walk_workflow(root, path, event, hits, seen, inherited=True)


def _current_repository() -> str:
    """The repository the judge reads; empty when the runner does not say."""
    return (os.environ.get("GITHUB_REPOSITORY") or "").strip()


def _other_repository_workflow(uses: str) -> bool:
    """True when ``uses`` names another repository's reusable workflow.

    The judge reads this checkout, so ``owner/repo/.github/workflows/name``
    names this tree's tests only when ``owner/repo`` is the repository being
    judged (``GITHUB_REPOSITORY``). A reference to any other repository is that
    tree's tests, never this one's: it is skipped, not mapped onto a
    same-named file here, whatever its pin — a full 40-hex commit SHA resolves
    exactly like a branch or tag.
    """
    path = uses.split("@", 1)[0]
    if path.startswith("./"):
        return False
    marker = ".github/workflows/"
    index = path.find(marker)
    if index <= 0:
        return False
    owner_repo = path[:index].rstrip("/")
    current = _current_repository()
    return bool(current) and owner_repo.casefold() != current.casefold()


def _local_workflow(uses: str) -> str | None:
    path = uses.split("@", 1)[0]
    if path.startswith("./"):
        path = path[2:]
    marker = ".github/workflows/"
    # org-ci.yml calls this repository's own workflow by
    # Quantum-L9/l9-ci-core/.github/workflows/<name>@<sha>. The file in this
    # checkout is that workflow.
    index = path.find(marker)
    if index > 0:
        path = path[index:]
    if path.startswith(marker) and path.endswith((".yml", ".yaml")):
        return path
    return None


def _job_names_tests(job_name: str, job: Mapping[str, object]) -> bool:
    if re.search(r"test", job_name, re.IGNORECASE):
        return True
    steps = job.get("steps")
    if not isinstance(steps, list):
        return False
    return any(isinstance(step, dict) and _step_names_tests(step) for step in steps)


def _step_names_tests(step: Mapping[str, object]) -> bool:
    blob = f"{step.get('name', '')}\n{step.get('run', '')}"
    return bool(
        re.search(r"\b(pytest|unittest|repo-test)\b", blob)
        or re.search(r"\bmake\s+(test|repo-test)\b", blob)
    )


def _sonarish(value: str) -> bool:
    return "sonar" in value.lower()


def _text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return str(value)


def _definitely_false(expression: str | None) -> bool:
    if expression is None:
        return False
    compact = " ".join(expression.split()).lower()
    return compact in {"false", "${{ false }}", "${{false}}"}


def _holds(expression: str | None, events: set[str]) -> bool:
    if expression is None or expression.strip() == "":
        return True
    if _definitely_false(expression):
        return False
    compact = " ".join(expression.strip().split())
    if compact.lower() in {"true", "${{ true }}", "${{true}}", "always()"}:
        return True
    inner = compact
    if inner.startswith("${{") and inner.endswith("}}"):
        inner = inner[3:-2].strip()
    if not events:
        return True
    return any(_event_matches(inner, event) for event in events)


def _event_matches(expression: str, event: str) -> bool:
    parts = _split_top(expression, "||")
    return any(_and_matches(part, event) for part in parts)


def _and_matches(expression: str, event: str) -> bool:
    for part in _split_top(expression, "&&"):
        kind = _clause(part.strip(), event)
        if kind is False:
            return False
        if kind is None:
            return True
    return True


def _clause(text: str, event: str) -> bool | None:
    match = re.fullmatch(
        r"github\.event_name\s*([=!]=)\s*['\"]([^'\"]+)['\"]",
        text,
    )
    if match is None:
        lowered = text.lower()
        if lowered == "false":
            return False
        if lowered == "true":
            return True
        return None
    operator, expected = match.group(1), match.group(2)
    equals = expected == event
    return equals if operator == "==" else not equals


def _split_top(expression: str, separator: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    quote = ""
    index = 0
    while index < len(expression):
        char = expression[index]
        if quote:
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
            index += 1
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and expression.startswith(separator, index):
            parts.append(expression[start:index])
            index += len(separator)
            start = index
            continue
        index += 1
    parts.append(expression[start:])
    return parts or [expression]


def _workdir(step: Mapping[str, object], job: Mapping[str, object]) -> str:
    for source in (
        step.get("working-directory"),
        _nested_workdir(job.get("defaults")),
    ):
        if isinstance(source, str) and source.strip() and "${{" not in source:
            return source.strip().strip("/")
    return ""


def _own_checkout_path(step: Mapping[str, object]) -> str:
    """The ``path:`` an ``actions/checkout`` step puts *this* repository at.

    A checkout of another repository (``with.repository``) is not this
    revision, so it maps nothing.
    """

    uses = step.get("uses")
    if not isinstance(uses, str) or not uses.startswith("actions/checkout@"):
        return ""
    options = step.get("with")
    if not isinstance(options, dict):
        return ""
    repository = options.get("repository")
    if (
        isinstance(repository, str)
        and repository.strip()
        and ("github.repository" not in repository)
    ):
        return ""
    path = options.get("path")
    if not isinstance(path, str) or "${{" in path:
        return ""
    return path.strip().strip("/")


def _under_checkout(directory: str, checkout_paths: set[str]) -> str:
    """A working directory inside the checkout path, made revision-relative.

    ``actions/checkout`` with ``path: memory`` puts the revision at
    ``memory/``; a step with ``working-directory: memory`` runs at the
    revision root, not at ``<root>/memory``.
    """

    for prefix in sorted(checkout_paths, key=len, reverse=True):
        if directory == prefix:
            return ""
        if directory.startswith(prefix + "/"):
            return directory[len(prefix) + 1 :]
    return directory


# ── Scripts of another repository's checkout (EXTERNAL-CHECKOUT) ────────────
# A job's workspace is what its checkout steps put there, which need not be
# this revision at the root. A step may run a script of another repository's
# checkout; the judge cannot read that file, and it does not have to: whose
# file it is, is written in the workflow. It is that repository's code, judged
# where it lives, as `_other_repository_workflow` already decides for `uses:`.
#
# The claim must be proven by the job itself, before the step, from literals:
# an unconditional `actions/checkout` of a literal `owner/name` that is not the
# judged repository, at a literal path that holds the script. The innermost
# checkout holding the path decides. Anything less proves nothing and the
# script keeps the verdict it has without this section.
_JUDGED = "judged revision"
_UNPROVEN = ""
_REPOSITORY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
_ALWAYS_RUNS = frozenset({"", "true", "always()", "success()"})
# The refs of a checkout of this repository that are the revision under
# judgement. Another branch or tag holds other files.
_JUDGED_REFS = frozenset(
    {
        "github.sha",
        "github.ref",
        "github.head_ref",
        "github.event.pull_request.head.sha",
        "github.event.pull_request.head.ref",
    }
)
# A shell text that may leave the step's directory: after it, a relative path
# is not known to be under any checkout.
_CHANGES_DIRECTORY = re.compile(
    r"(?<![\w./-])(?:cd|pushd|popd)(?![\w./-])|(?<!\S)(?:-[CD]|--chdir|--directory)"
)


@dataclass(frozen=True)
class _Workspace:
    """Where a step runs, and which repository each checkout path holds."""

    owners: tuple[tuple[str, str], ...]
    directory: str

    def place(self, token: str) -> tuple[str, str]:
        """``(owner, path inside that checkout)`` of a literal relative path."""

        relative = token.strip().strip("'\"")
        if relative.startswith(("/", "~")) or ".." in relative.split("/"):
            return _UNPROVEN, ""
        path = posixpath.normpath(posixpath.join(self.directory, relative))
        best: tuple[str, str] | None = None
        for prefix, owner in self.owners:
            held = prefix == "" or path.startswith(prefix + "/")
            if held and (best is None or len(prefix) > len(best[0])):
                best = (prefix, owner)
        if best is None:
            return _UNPROVEN, ""
        prefix, owner = best
        return owner, path[len(prefix) + 1 :] if prefix else path


class _Checkouts:
    """The checkouts of one job, in step order."""

    def __init__(self) -> None:
        self.owners: dict[str, str] = {}
        # A checkout that may hold this repository landed at a path the judge
        # cannot read, so it may be anywhere, another checkout included.
        self.unplaced = False

    def observe(self, step: Mapping[str, object]) -> None:
        uses = step.get("uses")
        if not isinstance(uses, str) or not uses.strip().startswith(
            "actions/checkout@"
        ):
            return
        options = step.get("with")
        if options is None:
            options = {}
        if not isinstance(options, dict):
            self.unplaced = True
            return
        owner = _checkout_owner(options)
        path = _literal_directory(options.get("path"))
        if path is None:
            self.unplaced = self.unplaced or owner in {_JUDGED, _UNPROVEN}
            return
        condition = _bare_expression(_text(step.get("if")) or "").lower()
        self.owners[path] = owner if condition in _ALWAYS_RUNS else _UNPROVEN

    def workspace(
        self, step: Mapping[str, object], job: Mapping[str, object]
    ) -> _Workspace | None:
        """The workspace a run step sees, or ``None`` when it proves nothing."""

        if self.unplaced or not self.owners:
            return None
        declared = _text(step.get("working-directory")) or ""
        if not declared.strip():
            declared = _text(_nested_workdir(job.get("defaults"))) or ""
        directory = _literal_directory(declared)
        if directory is None:
            return None
        return _Workspace(tuple(self.owners.items()), directory)


def _bare_expression(value: str) -> str:
    """``value`` on one line, without one enclosing ``${{ }}``."""

    compact = " ".join(value.split())
    if (
        compact.startswith("${{")
        and compact.endswith("}}")
        and "${{" not in compact[3:]
    ):
        return compact[3:-2].strip()
    return compact


def _literal_directory(value: object) -> str | None:
    """A literal directory inside the workspace (``""`` is its root)."""

    if value is None:
        return ""
    if not isinstance(value, str) or "$" in value:
        return None
    text = value.strip()
    if text.startswith(("/", "~")) or ".." in text.split("/"):
        return None
    normalized = posixpath.normpath(text)
    return "" if normalized == "." else normalized


def _checkout_owner(options: Mapping[str, object]) -> str:
    """Whose files a checkout step holds: the judged revision, the literal
    ``owner/name`` of another repository, or unproven."""

    declared = _text(options.get("repository")) or ""
    named = declared.strip()
    current = _current_repository()
    if (
        named
        and _bare_expression(named) != "github.repository"
        and (named.casefold() != current.casefold())
    ):
        # Without GITHUB_REPOSITORY no name is known to be another repository.
        external = current and _REPOSITORY_NAME.fullmatch(named)
        return named if external else _UNPROVEN
    ref = _bare_expression(_text(options.get("ref")) or "")
    if ref and not all(part.strip() in _JUDGED_REFS for part in _split_top(ref, "||")):
        return _UNPROVEN
    return _JUDGED


def _with_workflow_workdir(
    job: Mapping[str, object], workflow_workdir: object
) -> Mapping[str, object]:
    """A job seen with the workflow-level ``defaults.run.working-directory``.

    GitHub applies step ``working-directory``, then job ``defaults``, then
    workflow ``defaults``. Ignoring the last made a relative pytest path
    resolve from the repository root and read as ZERO_TESTS.
    """

    if not isinstance(workflow_workdir, str) or not workflow_workdir.strip():
        return job
    if _nested_workdir(job.get("defaults")) is not None:
        return job
    defaults = job.get("defaults")
    merged = dict(defaults) if isinstance(defaults, dict) else {}
    run = merged.get("run")
    merged["run"] = {
        **(run if isinstance(run, dict) else {}),
        "working-directory": workflow_workdir,
    }
    return {**job, "defaults": merged}


def _nested_workdir(defaults: object) -> object:
    if not isinstance(defaults, dict):
        return None
    run = defaults.get("run")
    if not isinstance(run, dict):
        return None
    return run.get("working-directory")


def _scan_shell(
    root: Path,
    script: str,
    hits: list[_Hit],
    *,
    via: str,
    directory: str,
    depth: int,
    seen: set[str],
    test_recipe: bool = False,
    pins_allowed: bool = True,
    workspace: _Workspace | None = None,
) -> None:
    if depth > 8:
        hits.append(_Hit("UNKNOWN_SCRIPT", "nested script depth exceeded"))
        return
    stripped = _strip_heredocs(script)
    stripped = _strip_shell_comments(stripped)
    if _CHANGES_DIRECTORY.search(stripped):
        workspace = None
    arrays = _parse_arrays(stripped)
    stripped = _strip_arrays(stripped)
    arrays = {**_parse_literal_scalars(stripped), **arrays}
    logical = _join_continuations(stripped.splitlines())
    pins = _ContentPins(allowed=pins_allowed)
    for line in logical:
        pins.check_line(line)
        for statement in _split_statements(line):
            argv = _strip_subshell(_expand_tokens(_tokenize(statement), arrays))
            if not argv:
                continue
            pins.observe(argv)
            _classify_argv(
                root,
                argv,
                hits,
                via=via,
                directory=directory,
                depth=depth,
                seen=seen,
                test_recipe=test_recipe,
                pinned=pins.current(),
                pins_allowed=pins.allowed,
                workspace=workspace,
            )
            if {"source", "."}.intersection(argv[:2]):
                # A sourced script may change this shell's directory.
                workspace = None
        pins.pin_line(line)


# ── Content-pinned scripts outside the revision ─────────────────────────────
# A script outside the revision (an absolute, home-rooted or `..` path) is
# code the judge cannot read, so it is UNKNOWN_SCRIPT. One shape is decidable
# without reading it: the same script verified the exact bytes it is about to
# run against a literal SHA-256, under errexit, and nothing rewrote the path
# between the check and the run. Then the bytes are fixed by the revision (the
# digest is in it), a different file stops the script before it runs, and a
# script whose name does not say test, outside a test recipe, is a tool, not
# this repository's suite: the same standing a runner-temp tool and a
# variable-rooted setup script already have (#357). In a test recipe, or when
# the name says test, the pin changes nothing.
_SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")
# A pinned path is checked quoted and run unquoted; only characters the shell
# leaves alone in both (no tilde, backslash, glob, quote or expansion) keep
# them the same file.
_PIN_PATH_CHARACTERS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._/+-"
)
_SHA256_CHECK_OPTIONS = frozenset({"-c", "--check", "--strict", "-"})


def _sha256_pin(line: str) -> str | None:
    """The path ``echo|printf '<sha256>  <path>' | sha256sum -c`` checks.

    One pipe, a literal 64-hex digest and one literal path on the left, and on
    the right ``sha256sum`` or ``shasum -a 256`` with ``-c``/``--check`` and
    nothing but ``--strict`` and ``-`` beside it. Read by words, not by one
    backtracking pattern.
    """

    left, bar, right = line.partition("|")
    if not bar or "|" in right:
        return None
    words = _tokenize(left)
    if len(words) < 2 or words[0] not in {"echo", "printf"}:
        return None
    entry = " ".join(words[1:]).split()
    if len(entry) != 2 or not _SHA256_HEX.fullmatch(entry[0]):
        return None
    path = entry[1].removeprefix("*")
    if not path or not _PIN_PATH_CHARACTERS.issuperset(path):
        return None
    check = right.split()
    if check[:1] == ["sha256sum"]:
        options = check[1:]
    elif check[:1] == ["shasum"] and check[1:3] in (
        ["-a", "256"],
        ["--algorithm", "256"],
    ):
        options = check[3:]
    else:
        return None
    if not {"-c", "--check"}.intersection(options):
        return None
    if not _SHA256_CHECK_OPTIONS.issuperset(options):
        return None
    return path


_PIN_RUNNERS = frozenset({"bash", "sh", "dash", "source", "."})
# Before any pin, the only commands a pinning script may run: they fetch,
# print, check, make a directory or set a mode, and none of them runs code the
# judge cannot read or keeps running in the background. Anything else (a
# shell, cd, cp, tar, dd, a function, an alias, an export) ends pinning for
# the whole script, because what it changes cannot be bounded statically.
_PIN_PREAMBLE_COMMANDS = frozenset(
    {"curl", "wget", "echo", "printf", "sha256sum", "shasum", "mkdir", "chmod"}
)
# A job in which any step can leave a process running, or runs code the judge
# cannot read, can rewrite a checked path between the check and the run.
_BACKGROUND_WORDS = frozenset(
    {
        "nohup",
        "setsid",
        "disown",
        "coproc",
        "at",
        "batch",
        "daemon",
        "daemonize",
        "start-stop-daemon",
        "screen",
        "tmux",
        "systemd-run",
    }
)
_PIN_TRUSTED_ACTIONS = ("actions/checkout@",)
# Unquoted characters that make a line not straight-line, literal shell: a
# group or subshell, a substitution, or a glob.
_STRAIGHT_LINE_FORBIDDEN = frozenset("(){}`*?[]")


def _escaping_word(word: str) -> str:
    """``word`` without quotes and a leading redirection (``>/tmp/x``)."""

    return re.sub(r"^\d*[<>]+&?", "", word.strip().strip("'\""))


def _unquoted(line: str) -> str:
    """``line`` with every quoted span removed."""

    kept: list[str] = []
    quote = ""
    for char in line:
        if quote:
            if char == quote:
                quote = ""
            continue
        if char in {"'", '"'}:
            quote = char
            continue
        kept.append(char)
    return "".join(kept)


def _has_lone_ampersand(text: str) -> bool:
    """A ``&`` that sends a command to the background (not ``&&``, ``&>``,
    ``>&``, ``<&`` or ``|&``)."""

    for index, char in enumerate(text):
        if char != "&":
            continue
        before = text[index - 1] if index else ""
        after = text[index + 1] if index + 1 < len(text) else ""
        if before not in {"&", ">", "<", "|"} and after not in {"&", ">"}:
            return True
    return False


def _is_straight_line(line: str) -> bool:
    """Literal, unconditional shell: no compound command, function, subshell,
    substitution, glob, variable, ``&&``/``||`` chain or background job."""

    bare = _unquoted(line)
    if _STRAIGHT_LINE_FORBIDDEN.intersection(bare) or "$" in line:
        return False
    if "&&" in bare or "||" in bare:
        return False
    return not _has_lone_ampersand(bare)


def _starts_background(script: str) -> bool:
    """Whether a run step can leave a process running after it returns."""

    for line in _join_continuations(_strip_shell_comments(script).splitlines()):
        bare = _unquoted(line)
        if _has_lone_ampersand(bare):
            return True
        words = bare.split()
        if _BACKGROUND_WORDS.intersection(words):
            return True
        if {"docker", "podman"}.intersection(words) and {"-d", "--detach"}.intersection(
            words
        ):
            return True
    return False


def _job_allows_pins(job: Mapping[str, object], steps: Sequence[object]) -> bool:
    """A content pin is decided only in a job whose every step the judge reads.

    A container or service, an action other than checkout, or a run step that
    can leave a process in the background may rewrite a checked path while a
    later step runs it.
    """

    if job.get("container") or job.get("services"):
        return False
    for step in steps:
        if not isinstance(step, dict):
            return False
        uses = step.get("uses")
        if isinstance(uses, str) and not uses.strip().startswith(_PIN_TRUSTED_ACTIONS):
            return False
        run = step.get("run")
        if isinstance(run, str) and _starts_background(run):
            return False
    return True


def _step_is_inert(step: Mapping[str, object]) -> bool:
    """Checkout, or a run step that runs nothing: straight-line lines whose
    every statement is a preamble command or ``set``, with no prefix."""

    uses = step.get("uses")
    if isinstance(uses, str):
        return uses.strip().startswith(_PIN_TRUSTED_ACTIONS)
    run = step.get("run")
    if not isinstance(run, str):
        return False
    text = _strip_shell_comments(_strip_heredocs(run))
    for line in _join_continuations(text.splitlines()):
        if not _is_straight_line(line):
            return False
        for statement in _split_statements(line):
            words = _tokenize(statement)
            if not words:
                continue
            if words[0] != "set" and words[0] not in _PIN_PREAMBLE_COMMANDS:
                return False
    return True


_ASCII_LETTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")


def _flag_cluster_sets_e(word: str, sign: str) -> bool:
    """``set`` flags such as ``-euo`` / ``+e``: ``sign`` then letters, one ``e``."""

    flags = word[1:]
    return (
        word.startswith(sign)
        and bool(flags)
        and _ASCII_LETTERS.issuperset(flags)
        and "e" in flags
    )


class _ContentPins:
    """Paths a straight-line script pinned to a SHA-256 before running them.

    An allowlist, not a list of ways to rewrite a path. Pinning ends for the
    whole script at the first line that is not straight-line shell (a
    compound command, a function, a subshell, a substitution, a background
    job), at the first statement carrying an assignment or ``env`` prefix,
    and at the first statement whose command is not in
    ``_PIN_PREAMBLE_COMMANDS``. A pin counts only while errexit is on in this
    shell (``set -e``, ``set -o errexit``, ``set -euo pipefail``); ``set +e``
    drops every pin, and a pin line that masks its failure (``||``) pins
    nothing. Between a pin and its run the only statements allowed are
    ``chmod`` of pinned paths and a shell running a pinned path as its script
    with no other pinned path among its words; any other statement drops every
    pin. Then the bytes the run reads are the bytes the check read.
    """

    def __init__(self, *, allowed: bool = True) -> None:
        self.allowed = allowed
        self.errexit = False
        self.pinned: set[str] = set()

    def current(self) -> frozenset[str]:
        return frozenset(self.pinned)

    def disable(self) -> None:
        self.allowed = False
        self.pinned.clear()

    def check_line(self, line: str) -> None:
        if self.allowed and not _is_straight_line(line):
            self.disable()

    def observe(self, argv: Sequence[str]) -> None:
        if not self.allowed or not argv:
            return
        words = [_escaping_word(word) for word in argv]
        command = words[0]
        if _ASSIGNMENT.match(command) or command == "env":
            self.disable()
            return
        if command == "set":
            self._set(words[1:])
            return
        if self.pinned and self._keeps_pins(command, words[1:]):
            return
        self.pinned.clear()
        if command not in _PIN_PREAMBLE_COMMANDS:
            self.disable()

    def _keeps_pins(self, command: str, args: Sequence[str]) -> bool:
        operands = [word for word in args if not word.startswith("-")]
        if command == "chmod":
            # The first operand is the mode (``+x``, ``755``); the rest are paths.
            return len(operands) >= 2 and self.pinned.issuperset(operands[1:])
        if command in _PIN_RUNNERS and operands and operands[0] in self.pinned:
            rest = [word for word in args if word != operands[0]]
            return not any(path in word for word in rest for path in self.pinned)
        return False

    def _set(self, args: Sequence[str]) -> None:
        values = list(args)
        for index, word in enumerate(values):
            following = values[index + 1] if index + 1 < len(values) else ""
            if word == "-o" and following == "errexit":
                self.errexit = True
            elif word == "+o" and following == "errexit":
                self._errexit_off()
            elif _flag_cluster_sets_e(word, "-"):
                self.errexit = True
            elif _flag_cluster_sets_e(word, "+"):
                self._errexit_off()

    def _errexit_off(self) -> None:
        self.errexit = False
        self.pinned.clear()

    def pin_line(self, line: str) -> None:
        if not self.allowed or not self.errexit or "||" in line:
            return
        path = _sha256_pin(line)
        if path is not None:
            self.pinned.add(path)


# ── Node / TypeScript test commands ────────────────────────────────────────
# A JavaScript or TypeScript repository's suite is judged from Node evidence
# only: the runner's own arguments, the package.json script a package manager
# resolves to, the runner's own test-file discovery rules, and the literal
# script file. None of the Python machinery (pytest/unittest selections,
# markers, coverage switches, the `tests/` root heuristic, test-name
# patterns) decides what a Node command runs. The policy question is the
# judge's, and language-neutral: a run of the whole discovered suite on a
# judged event is a full suite, a strict nonempty subset is bounded, an empty
# selection is zero, and a selection the judge cannot read from the revision
# is UNKNOWN_SCRIPT.

_NODE_COMMAND_WORDS = frozenset(
    {"vitest", "node", "nodejs", "tsx", "npx", "npm", "pnpm", "yarn"}
)
_NODE_SKIP_DIRECTORIES = frozenset({"node_modules", ".git"})
_NODE_MAX_DEPTH = 8


def _is_node_command(word: str) -> bool:
    return Path(word).name in _NODE_COMMAND_WORDS


def _node_full(via: str, detail: str) -> _Hit:
    # Through the make test phase the language-neutral name applies, exactly
    # as for any other whole-tree repo-test; anywhere else the Node status.
    if via == "make":
        return _Hit("REPO_TEST_FULL", detail)
    return _Hit("FULL_NODE_SUITE", detail)


def _node_base(root: Path, directory: str) -> Path:
    return (root / directory).resolve() if directory else root.resolve()


def _node_inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _node_files(base: Path) -> list[str]:
    """Every file under ``base`` a Node runner could discover, as posix paths."""

    found: list[str] = []
    for current, directories, files in os.walk(base):
        directories[:] = sorted(
            name for name in directories if name not in _NODE_SKIP_DIRECTORIES
        )
        for name in sorted(files):
            path = Path(current) / name
            if path.stat().st_size > 0:
                found.append(path.relative_to(base).as_posix())
    return found


# vitest's default `include`: **/*.{test,spec}.?(c|m)[jt]s?(x)
_VITEST_TEST_FILE = re.compile(r"\.(?:test|spec)\.[cm]?[jt]sx?$")
# node --test default discovery (Node 22): **/*.test.*, **/*-test.*,
# **/*_test.*, **/test-*.*, **/test.*, and every script under a test/
# directory, for .js/.cjs/.mjs and, with a TypeScript loader, .ts/.cts/.mts.
_NODE_TEST_EXTENSION = re.compile(r"\.[cm]?[jt]s$")
_NODE_TEST_NAME = re.compile(r"(?:^test\.|^test-|[._-]test\.)")


def _node_test_default(relative: str) -> bool:
    name = relative.rsplit("/", 1)[-1]
    if not _NODE_TEST_EXTENSION.search(name):
        return False
    if _NODE_TEST_NAME.search(name):
        return True
    return "test" in relative.split("/")[:-1]


def _classify_node_command(
    root: Path,
    argv: Sequence[str],
    hits: list[_Hit],
    *,
    via: str,
    directory: str,
    depth: int,
    seen: set[str],
    test_recipe: bool,
) -> None:
    """Dispatch one Node-ecosystem command by its command word."""

    if depth > _NODE_MAX_DEPTH:
        hits.append(_Hit("UNKNOWN_SCRIPT", "nested Node script depth exceeded"))
        return
    words = list(argv)
    base = Path(words[0]).name
    if base == "npx":
        _node_runner(root, words[1:], hits, via, directory, depth, seen, test_recipe)
        return
    if base in {"npm", "pnpm", "yarn"}:
        _node_package_manager(
            root, words, hits, via, directory, depth, seen, test_recipe
        )
        return
    if base == "vitest":
        hits.append(_classify_vitest(root, words[1:], directory, via))
        return
    if base in {"node", "nodejs", "tsx"}:
        _classify_node(root, words, hits, via, directory, test_recipe)


_NODE_RUNNER_VALUE_OPTIONS = frozenset(
    {"-p", "--package", "-w", "--workspace", "--prefix", "-C", "--dir", "--filter"}
)


def _node_runner_binary(words: Sequence[str]) -> list[str] | None:
    """The binary a runner runs, with its arguments; None for a command string.

    An option that takes a value consumes the next word; ``--opt=value`` is
    one word. ``-c`` / ``--call`` hands the runner a shell string the judge
    does not read.
    """

    rest = list(words)
    while rest and rest[0] != "--" and rest[0].startswith("-"):
        if rest[0] in {"-c", "--call"}:
            return None
        rest = rest[2:] if rest[0] in _NODE_RUNNER_VALUE_OPTIONS else rest[1:]
    if rest and rest[0] == "--":
        rest = rest[1:]
    return rest


def _node_runner(
    root: Path,
    words: Sequence[str],
    hits: list[_Hit],
    via: str,
    directory: str,
    depth: int,
    seen: set[str],
    test_recipe: bool,
) -> None:
    """``npx`` / ``npm exec`` / ``pnpm exec``: judge the binary they run."""

    rest = _node_runner_binary(words)
    if rest is None:
        if test_recipe:
            hits.append(_Hit("UNKNOWN_SCRIPT", "node runner command string is unread"))
        return
    if not rest:
        return
    if _is_node_command(rest[0]):
        _classify_node_command(
            root,
            rest,
            hits,
            via=via,
            directory=directory,
            depth=depth + 1,
            seen=seen,
            test_recipe=test_recipe,
        )
    elif test_recipe:
        hits.append(_Hit("UNKNOWN_SCRIPT", f"node runner binary {rest[0]} is unjudged"))


# Package-manager subcommands that install, build or inspect; none runs a suite.
_PACKAGE_MANAGER_NON_TEST = frozenset(
    {"ci", "install", "i", "add", "audit", "ls", "list", "outdated", "prune", "rebuild"}
)


def _package_script_name(manager: str, rest: Sequence[str]) -> str | None:
    """The ``package.json`` script a package-manager call runs.

    ``""`` is a call that runs no script (install, audit, bare ``run``);
    ``None`` is a subcommand the judge does not read.
    """

    sub = rest[0]
    if sub in _PACKAGE_MANAGER_NON_TEST:
        return ""
    if sub in {"test", "t", "tst"}:
        return "test"
    if sub in {"run", "run-script", "rum", "urn"}:
        names = [word for word in rest[1:] if not word.startswith("-")]
        return names[0] if names else ""
    return sub if manager in {"pnpm", "yarn"} else None


def _node_package_manager(
    root: Path,
    words: Sequence[str],
    hits: list[_Hit],
    via: str,
    directory: str,
    depth: int,
    seen: set[str],
    test_recipe: bool,
) -> None:
    """``npm test``, ``npm run <name>``, ``pnpm <name>``, ``npm exec <bin>``.

    A script name resolves to the literal command in this package's
    ``package.json`` ``scripts``, which is then judged as shell. A script that
    is absent or not a literal string is UNKNOWN_SCRIPT in the test phase.
    """

    manager = Path(words[0]).name
    rest = list(words[1:])
    while rest and rest[0].startswith("-"):
        rest = rest[1:]
    if not rest:
        return
    if rest[0] in {"exec", "x", "dlx"}:
        _node_runner(root, rest[1:], hits, via, directory, depth, seen, test_recipe)
        return
    name = _package_script_name(manager, rest)
    if name is None:
        if test_recipe:
            hits.append(_Hit("UNKNOWN_SCRIPT", f"{manager} {rest[0]} is unjudged"))
        return
    if name:
        _run_package_script(root, name, hits, via, directory, depth, seen, test_recipe)


def _run_package_script(
    root: Path,
    name: str,
    hits: list[_Hit],
    via: str,
    directory: str,
    depth: int,
    seen: set[str],
    test_recipe: bool,
) -> None:
    script = _package_script(root, directory, name)
    if script is None:
        if test_recipe:
            hits.append(
                _Hit("UNKNOWN_SCRIPT", f"package.json script {name} is not literal")
            )
        return
    key = f"package.json:{directory}:{name}"
    if key in seen:
        hits.append(_Hit("UNKNOWN_SCRIPT", f"package.json script {name} recurses"))
        return
    _scan_shell(
        root,
        script,
        hits,
        via=via,
        directory=directory,
        depth=depth + 1,
        seen=seen | {key},
        test_recipe=test_recipe,
    )


def _package_script(root: Path, directory: str, name: str) -> str | None:
    path = _node_base(root, directory) / "package.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    scripts = data.get("scripts") if isinstance(data, dict) else None
    value = scripts.get(name) if isinstance(scripts, dict) else None
    return value if isinstance(value, str) and value.strip() else None


_VITEST_RUN_COMMANDS = frozenset({"run", "watch", "dev"})
_VITEST_UNJUDGED_COMMANDS = frozenset({"related", "bench", "init", "typecheck"})
_VITEST_VALUE = frozenset(
    {
        "-t",
        "--testNamePattern",
        "--reporter",
        "--outputFile",
        "--pool",
        "--environment",
        "--maxWorkers",
        "--minWorkers",
        "--testTimeout",
        "--hookTimeout",
        "--teardownTimeout",
        "--retry",
        "--bail",
        "--mode",
        "--shard",
    }
)
_VITEST_FLAGS = frozenset(
    {
        "--run",
        "--watch",
        "--no-watch",
        "--passWithNoTests",
        "--coverage",
        "--globals",
        "--isolate",
        "--no-isolate",
        "--fileParallelism",
        "--no-file-parallelism",
        "-u",
        "--update",
        "--allowOnly",
        "--hideSkippedTests",
        "--silent",
        "--clearScreen",
        "--no-color",
        "--color",
        "--logHeapUsage",
        "--expandSnapshotDiff",
    }
)
_VITEST_DOTTED_PREFIXES = ("--coverage.", "--sequence.", "--reporter.")
_VITEST_SELECTION_OPTIONS = frozenset({"-c", "--config", "--dir"})


@dataclass
class _VitestArgs:
    filters: list[str]
    scan: str | None = None
    config: str | None = None


def _classify_vitest(root: Path, args: Sequence[str], directory: str, via: str) -> _Hit:
    """Judge one vitest run by vitest's own selection rules.

    The suite is the files vitest's config ``include`` / ``exclude`` select
    (vitest's defaults when the config sets neither) under the package root.
    ``--dir`` scans one directory, and a positional argument is a filter
    that keeps the files whose path contains it. All of the suite is the full
    suite, a strict nonempty subset is bounded, none of it is zero. ``-t``
    filters test names inside every file and does not narrow the files. A
    ``$`` selection, ``--changed``, ``--project``, ``related``, an option the
    judge does not know, or a config it cannot read is UNKNOWN_SCRIPT.
    """

    values = _vitest_run_arguments(list(args))
    if isinstance(values, _Hit):
        return values
    parsed = _vitest_parse(values)
    if isinstance(parsed, _Hit):
        return parsed
    for token in [*parsed.filters, parsed.scan or "", parsed.config or ""]:
        if "$" in token:
            return _Hit("UNKNOWN_SCRIPT", f"vitest selection {token} is not literal")
    package = _node_base(root, directory)
    patterns = _vitest_patterns(root, package, parsed.config)
    if isinstance(patterns, _Hit):
        return patterns
    include, exclude = patterns
    suite = [
        path
        for path in _node_files(package)
        if any(rule(path) for rule in include)
        and not any(rule(path) for rule in exclude)
    ]
    selected = _vitest_select(root, package, parsed, suite)
    if isinstance(selected, _Hit):
        return selected
    detail = " ".join(
        [
            "vitest",
            *(["--config", parsed.config] if parsed.config is not None else []),
            *(["--dir", parsed.scan] if parsed.scan is not None else []),
            *parsed.filters,
        ]
    )
    return _node_verdict(suite, selected, detail, via)


def _vitest_run_arguments(values: list[str]) -> list[str] | _Hit:
    """The arguments after vitest's subcommand, or the verdict it forces."""

    if not values or values[0].startswith("-"):
        return values
    command = values[0]
    if command == "list":
        return _Hit("COLLECT_ONLY", "vitest list runs no test")
    if command in _VITEST_RUN_COMMANDS:
        return values[1:]
    if command in _VITEST_UNJUDGED_COMMANDS:
        return _Hit("UNKNOWN_SCRIPT", f"vitest {command} is not a judged suite run")
    return values


def _vitest_parse(values: Sequence[str]) -> _VitestArgs | _Hit:
    parsed = _VitestArgs(filters=[])
    index = 0
    while index < len(values):
        step = _vitest_option(values, index, parsed)
        if isinstance(step, _Hit):
            return step
        index = step
    return parsed


def _option_value(values: Sequence[str], index: int) -> tuple[str, int] | None:
    """An option's value, attached (``--opt=v``) or as the next word."""

    token = values[index]
    if "=" in token:
        return token.split("=", 1)[1], index + 1
    if index + 1 >= len(values):
        return None
    return values[index + 1], index + 2


def _vitest_option(
    values: Sequence[str], index: int, parsed: _VitestArgs
) -> int | _Hit:
    """Consume one vitest argument into ``parsed``; return the next index."""

    token = values[index]
    name = token.split("=", 1)[0]
    if name in _VITEST_SELECTION_OPTIONS:
        found = _option_value(values, index)
        if found is None:
            return _Hit("UNKNOWN_SCRIPT", f"vitest option {name} has no value")
        if name == "--dir":
            parsed.scan = found[0].strip("'\"")
        else:
            parsed.config = found[0].strip("'\"")
        return found[1]
    if token in _VITEST_FLAGS:
        return index + 1
    if token in _VITEST_VALUE:
        if index + 1 >= len(values):
            return _Hit("UNKNOWN_SCRIPT", f"vitest option {token} has no value")
        return index + 2
    if name.startswith(_VITEST_DOTTED_PREFIXES) or (
        "=" in token and (name in _VITEST_VALUE or name in _VITEST_FLAGS)
    ):
        return index + 1
    if token.startswith("-"):
        return _Hit("UNKNOWN_SCRIPT", f"unclassified vitest option {token}")
    parsed.filters.append(token.strip("'\""))
    return index + 1


def _vitest_select(
    root: Path, package: Path, parsed: _VitestArgs, suite: Sequence[str]
) -> list[str] | _Hit:
    selected = list(suite)
    if parsed.scan is not None:
        target = (package / parsed.scan).resolve()
        if not _node_inside(root, target):
            return _Hit("UNKNOWN_SCRIPT", f"vitest --dir {_ESCAPES}")
        prefix = target.relative_to(package).as_posix() if target != package else ""
        if prefix:
            selected = [
                path
                for path in selected
                if path == prefix or path.startswith(prefix + "/")
            ]
    if parsed.filters:
        needles = [
            token[2:] if token.startswith("./") else token for token in parsed.filters
        ]
        selected = [path for path in selected if any(n in path for n in needles)]
    return selected


_VITEST_CONFIG_NAMES = tuple(
    f"{stem}.config.{extension}"
    for stem in ("vitest", "vite")
    for extension in ("ts", "mts", "cts", "js", "mjs", "cjs")
)
# vitest's default exclude: node_modules, dist, cypress, editor and tool
# caches, and tool configuration files.
_VITEST_DEFAULT_EXCLUDE_DIRECTORIES = frozenset(
    {"node_modules", "dist", "cypress", ".idea", ".git", ".cache", ".output", ".temp"}
)
_VITEST_TOOL_CONFIG = re.compile(
    r"(?:^|/)(?:karma|rollup|webpack|vite|vitest|jest|ava|babel|nyc|cypress|tsup"
    r"|build|eslint|prettier)\.config\.[^/]*$"
)
_JS_STRING = re.compile(r"'([^'\\]*)'|\"([^\"\\]*)\"")

_PathRule = Callable[[str], bool]


def _vitest_default_include(path: str) -> bool:
    return bool(_VITEST_TEST_FILE.search(path))


def _vitest_default_exclude(path: str) -> bool:
    parts = path.split("/")
    if any(part in _VITEST_DEFAULT_EXCLUDE_DIRECTORIES for part in parts[:-1]):
        return True
    return bool(_VITEST_TOOL_CONFIG.search(path))


def _vitest_patterns(
    root: Path, package: Path, explicit: str | None
) -> tuple[list[_PathRule], list[_PathRule]] | _Hit:
    """The include and exclude rules vitest will apply, from its config.

    The config is read only for literal string arrays under ``include:`` and
    ``exclude:``. A key that appears more than once, or whose value is not a
    literal array of plain globs, leaves the selection unread: UNKNOWN_SCRIPT,
    never the defaults. A config that sets neither key, or no config, uses
    vitest's defaults. ``--config`` naming a file that is not in the revision
    is UNKNOWN_SCRIPT.
    """

    path = _vitest_config_file(root, package, explicit)
    if isinstance(path, _Hit):
        return path
    rules: dict[str, list[_PathRule]] = {
        "include": [_vitest_default_include],
        "exclude": [_vitest_default_exclude],
    }
    if path is None:
        return rules["include"], rules["exclude"]
    try:
        text = re.sub(r"//[^\n]*", "", path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return _Hit("UNKNOWN_SCRIPT", f"vitest config {path.name} is unreadable")
    name = path.relative_to(package).as_posix()
    for key in ("include", "exclude"):
        found = _vitest_config_rules(text, key, name)
        if isinstance(found, _Hit):
            return found
        if found is not None:
            rules[key] = found
    return rules["include"], rules["exclude"]


def _vitest_config_file(
    root: Path, package: Path, explicit: str | None
) -> Path | None | _Hit:
    if explicit is None:
        found = (package / name for name in _VITEST_CONFIG_NAMES)
        return next((item for item in found if item.is_file()), None)
    path = (package / explicit).resolve()
    if not _node_inside(root, path) or not path.is_file():
        return _Hit("UNKNOWN_SCRIPT", f"vitest config {explicit} {_NOT_IN_REVISION}")
    return path


def _vitest_config_rules(
    text: str, key: str, name: str
) -> list[_PathRule] | None | _Hit:
    """One config key's glob rules; None when the config does not set it."""

    positions = [match.end() for match in re.finditer(rf"\b{key}\s*:", text)]
    if not positions:
        return None
    if len(positions) > 1:
        return _Hit("UNKNOWN_SCRIPT", f"vitest config {name} sets {key} more than once")
    globs = _js_string_array(text, positions[0])
    if globs is None:
        return _Hit(
            "UNKNOWN_SCRIPT", f"vitest config {name} {key} is not a literal array"
        )
    rules: list[_PathRule] = []
    for glob in globs:
        if "(" in glob or "!" in glob:
            return _Hit("UNKNOWN_SCRIPT", f"vitest config {name} glob {glob} is unread")
        glob = glob[2:] if glob.startswith("./") else glob
        rules.extend(_glob_rule(item) for item in _expand_braces(glob))
    return rules


def _js_string_array(text: str, start: int) -> list[str] | None:
    """The strings of a literal ``[ 'a', "b" ]`` array at ``start``, else None.

    Anything inside the brackets other than quoted strings, commas and
    whitespace (a variable, a spread, a call, a nested array) is not a
    literal array.
    """

    rest = text[start:].lstrip()
    close = rest.find("]")
    if not rest.startswith("[") or close == -1:
        return None
    body = rest[1:close]
    values = [first or second for first, second in _JS_STRING.findall(body)]
    leftover = _JS_STRING.sub(",", body).replace(",", "")
    return None if leftover.strip() else values


def _glob_rule(pattern: str) -> _PathRule:
    regex = _node_glob(pattern)

    def matches(path: str) -> bool:
        return regex.fullmatch(path) is not None

    return matches


def _expand_braces(pattern: str) -> list[str]:
    start = pattern.find("{")
    if start == -1:
        return [pattern]
    close = pattern.find("}", start)
    if close == -1:
        return [pattern]
    head, body, tail = pattern[:start], pattern[start + 1 : close], pattern[close + 1 :]
    return [
        expanded
        for option in body.split(",")
        for expanded in _expand_braces(head + option + tail)
    ]


def _node_verdict(
    suite: Sequence[str], selected: Sequence[str], detail: str, via: str
) -> _Hit:
    if not selected:
        return _Hit("ZERO_TESTS", f"{detail} selects no test file")
    if set(suite) <= set(selected):
        return _node_full(via, f"{detail} runs every discovered test file")
    return _Hit("BOUNDED", f"{detail} ({len(selected)} of {len(suite)} test files)")


_NODE_VALUE = frozenset(
    {
        "--import",
        "--require",
        "-r",
        "--loader",
        "--experimental-loader",
        "--test-reporter",
        "--test-reporter-destination",
        "--test-name-pattern",
        "--test-skip-pattern",
        "--test-concurrency",
        "--test-timeout",
        "--test-shard",
        "--conditions",
        "-C",
        "--env-file",
        "--input-type",
    }
)
_NODE_EVAL = frozenset({"-e", "--eval", "-p", "--print", "-c", "--check"})


@dataclass
class _NodeArgs:
    test_mode: bool = False
    files: list[str] = field(default_factory=list)
    script: str | None = None


def _node_arguments(values: Sequence[str]) -> _NodeArgs | _Hit | None:
    """Split ``node`` arguments; None for ``-e`` / ``-p`` / ``--check``."""

    parsed = _NodeArgs()
    index = 0
    while index < len(values):
        token = values[index]
        if token in _NODE_EVAL:
            return None
        if token in _NODE_VALUE and index + 1 >= len(values):
            return _Hit("UNKNOWN_SCRIPT", f"node option {token} has no value")
        if token.startswith("-"):
            parsed.test_mode = parsed.test_mode or token == "--test"
            index += 2 if token in _NODE_VALUE else 1
            continue
        if parsed.test_mode:
            parsed.files = list(values[index:])
        else:
            parsed.script = token
        break
    return parsed


def _classify_node(
    root: Path,
    words: Sequence[str],
    hits: list[_Hit],
    via: str,
    directory: str,
    test_recipe: bool,
) -> None:
    """Judge ``node`` / ``tsx``: the built-in test runner, or a script.

    ``node --test`` (and ``tsx --test``) is Node's own runner, judged by
    Node's own discovery. ``node <script>`` runs a program that decides its
    selection when it runs; the judge does not evaluate JavaScript, so in the
    required make test phase it is UNKNOWN_SCRIPT, and elsewhere it is not a
    test command, as for any unclassified command. ``node -e`` is not one.
    """

    parsed = _node_arguments(words[1:])
    if parsed is None:
        return
    if isinstance(parsed, _Hit):
        hits.append(parsed)
        return
    if parsed.test_mode:
        hits.append(_classify_node_test(root, parsed.files, directory, via))
        return
    if parsed.script is None or not test_recipe:
        return
    script = parsed.script
    path = (_node_base(root, directory) / script.strip("'\"")).resolve()
    if "$" in script or not _node_inside(root, path) or not path.is_file():
        detail = f"node script {script} {_NOT_IN_REVISION}"
    else:
        detail = f"node {script} decides its test selection when it runs"
    hits.append(_Hit("UNKNOWN_SCRIPT", detail))


_GLOB_CHARS = ("*", "?", "[")


def _classify_node_test(
    root: Path, args: Sequence[str], directory: str, via: str
) -> _Hit:
    """``node --test [files...]`` by Node's own discovery and globbing.

    With no arguments Node runs its default discovery set. Each argument is a
    literal file, a directory (its discovered test files) or a glob; Node runs
    every file a glob matches, whatever its name. All of the discovery set is
    the full suite.
    """

    patterns = _node_test_patterns(args)
    if isinstance(patterns, _Hit):
        return patterns
    package = _node_base(root, directory)
    files = _node_files(package)
    suite = [path for path in files if _node_test_default(path)]
    if not patterns:
        return _node_verdict(suite, suite, "node --test", via)
    selected: set[str] = set()
    for pattern in patterns:
        found = _node_test_matches(root, package, files, suite, pattern)
        if isinstance(found, _Hit):
            return found
        selected.update(found)
    detail = "node --test " + " ".join(patterns)
    return _node_verdict(suite, sorted(selected), detail, via)


def _node_test_patterns(args: Sequence[str]) -> list[str] | _Hit:
    patterns: list[str] = []
    for token in args:
        if token.startswith("-"):
            return _Hit("UNKNOWN_SCRIPT", f"node --test option after files {token}")
        value = token.strip("'\"")
        if "$" in value or "{" in value:
            return _Hit(
                "UNKNOWN_SCRIPT", f"node --test selection {value} is not literal"
            )
        patterns.append(value[2:] if value.startswith("./") else value)
    return patterns


def _node_test_matches(
    root: Path,
    package: Path,
    files: Sequence[str],
    suite: Sequence[str],
    pattern: str,
) -> list[str] | _Hit:
    if any(char in pattern for char in _GLOB_CHARS):
        regex = _node_glob(pattern)
        return [path for path in files if regex.fullmatch(path)]
    target = (package / pattern).resolve()
    if not _node_inside(root, target):
        return _Hit("UNKNOWN_SCRIPT", f"node --test path {_ESCAPES}")
    relative = target.relative_to(package).as_posix() if target != package else ""
    if target.is_file():
        return [relative]
    if not target.is_dir():
        return []
    return [path for path in suite if not relative or path.startswith(relative + "/")]


def _node_glob(pattern: str) -> re.Pattern[str]:
    """Node's ``fs.glob`` subset: ``**`` spans directories, ``*`` and ``?`` do not."""

    out = ""
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if pattern.startswith("**/", index):
            out += "(?:.*/)?"
            index += 3
            continue
        if pattern.startswith("**", index):
            out += ".*"
            index += 2
            continue
        if char == "*":
            out += "[^/]*"
        elif char == "?":
            out += "[^/]"
        elif char == "[":
            close = pattern.find("]", index)
            if close == -1:
                out += re.escape(char)
            else:
                out += pattern[index : close + 1]
                index = close + 1
                continue
        else:
            out += re.escape(char)
        index += 1
    return re.compile(out)


def _classify_argv(
    root: Path,
    argv: Sequence[str],
    hits: list[_Hit],
    *,
    via: str,
    directory: str,
    depth: int,
    seen: set[str],
    test_recipe: bool = False,
    pinned: frozenset[str] = frozenset(),
    pins_allowed: bool = True,
    workspace: _Workspace | None = None,
) -> None:
    argv = _strip_command_prefix(argv)
    if not argv:
        return
    command = argv[0]
    if _MAKE_FUNCTION_PLACEHOLDER in command:
        # The command word came from a GNU make function the judge cannot
        # evaluate. An interpreter chosen by `$(shell ...)` or `$(if ...)` is
        # still Python when its arguments are Python's (`-m pytest`, a .py
        # path); those are judged as Python. Anything else is undecided in a
        # test recipe and not a test command elsewhere.
        if _python_arguments(argv[1:]):
            _classify_python(
                root,
                ["python3", *argv[1:]],
                hits,
                via=via,
                directory=directory,
                depth=depth,
                seen=seen,
                test_recipe=test_recipe,
            )
        elif test_recipe:
            hits.append(
                _Hit("UNKNOWN_SCRIPT", f"make function in command word {command}")
            )
        return
    if _is_node_command(command):
        _classify_node_command(
            root,
            argv,
            hits,
            via=via,
            directory=directory,
            depth=depth,
            seen=seen,
            test_recipe=test_recipe,
        )
        return
    base = Path(command).name
    if base in _PYTEST_COMMANDS:
        hits.append(_retag(_classify_pytest(root, argv[1:], directory), via))
        return
    if base in {"python", "python3"} or base.startswith("python3."):
        _classify_python(
            root,
            list(argv),
            hits,
            via=via,
            directory=directory,
            depth=depth,
            seen=seen,
            test_recipe=test_recipe,
            workspace=workspace,
        )
        return
    if base == "coverage" and "pytest" in argv:
        index = list(argv).index("pytest")
        hits.append(_retag(_classify_pytest(root, argv[index + 1 :], directory), via))
        return
    if base == "make":
        _classify_make(root, list(argv[1:]), hits, directory)
        return
    if base in {"bash", "sh", "dash", "source", "."}:
        _follow_shell(
            root,
            list(argv),
            hits,
            via=via,
            directory=directory,
            depth=depth,
            seen=seen,
            test_recipe=test_recipe,
            pinned=pinned,
            pins_allowed=pins_allowed,
            workspace=workspace,
        )
        return
    if command.startswith("./") or command.endswith((".sh", ".bash", ".py")):
        _follow_path(
            root,
            command,
            hits,
            via=via,
            directory=directory,
            depth=depth,
            seen=seen,
            test_recipe=test_recipe,
            pinned=pinned,
            pins_allowed=pins_allowed,
            workspace=workspace,
        )
        return
    if "$" in command and (
        "/" in command
        or command.endswith((".sh", ".bash", ".py"))
        or command.startswith("./")
    ):
        # A tool the job installed under the runner temp directory is not
        # this repository's test suite. CodeQL and the canary provisioner
        # both land there.
        if "RUNNER_TEMP" in command or "runner.temp" in command:
            return
        if test_recipe or _names_a_test(command):
            hits.append(_Hit("UNKNOWN_SCRIPT", f"unresolved script {command}"))


_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
_ENV_VALUE_OPTIONS = frozenset({"-u", "--unset", "-C", "--chdir"})


def _unreadable_assignment(word: str) -> bool:
    """An array append or a command-substitution assignment.

    The tokenizer cannot split nested quotes in a substitution, so such a
    statement is not read as a command; this is what the judge did before
    prefix assignments were stripped.
    """

    if "+=" in word.split("=", 1)[0] + "=":
        return True
    return bool(_ASSIGNMENT.match(word)) and ("$(" in word or "`" in word)


def _drop_env_wrapper(words: list[str]) -> list[str]:
    """Drop ``env`` and its options; ``-u NAME`` and ``-C DIR`` take a value."""

    rest = words[1:]
    while rest and rest[0].startswith("-"):
        rest = rest[2:] if rest[0] in _ENV_VALUE_OPTIONS else rest[1:]
    return rest


def _strip_subshell(argv: list[str]) -> list[str]:
    """Drop the grouping parentheses of ``( cd x && pytest -q )``.

    The statement splitter cuts a subshell at ``&&``, so the opening ``(``
    sticks to the first word and the closing ``)`` to the last (``-q)``).
    Only an unbalanced bracket is dropped; ``$(...)`` stays whole.
    """

    words = list(argv)
    if words and words[0].startswith("(") and not words[0].startswith("$("):
        words[0] = words[0].lstrip("(")
        if not words[0]:
            words = words[1:]
    if words:
        last = words[-1]
        while last.endswith(")") and last.count(")") > last.count("("):
            last = last[:-1]
        if last:
            words[-1] = last
        else:
            words = words[:-1]
    return words


_UV_VALUE_OPTIONS = frozenset(
    {
        "--with",
        "--with-editable",
        "--with-requirements",
        "--extra",
        "--group",
        "--python",
        "--directory",
        "--project",
        "--env-file",
        "--index",
        "--index-url",
        "--extra-index-url",
        "--find-links",
        "--config-file",
        "--cache-dir",
        "--color",
        "--no-binary",
        "--only-binary",
        "--resolution",
        "--prerelease",
        "--from",
    }
)


def _drop_tool_run(words: Sequence[str], command_index: int) -> list[str]:
    """Drop ``uv run`` / ``uvx`` and their options, keeping the wrapped command.

    ``uv run pytest tests/unit`` runs pytest exactly as ``pytest tests/unit``
    does. Without this the judge saw no selection at all in a uv-managed
    repository and returned ``ZERO_TESTS`` for a bounded fast suite. An option
    that takes a value consumes the next word; ``--opt=value`` is one word.
    """

    rest = list(words[command_index:])
    while rest:
        token = rest[0]
        if token == "--":
            return rest[1:]
        if token in _UV_VALUE_OPTIONS:
            rest = rest[2:]
            continue
        if token.startswith("-"):
            rest = rest[1:]
            continue
        return rest
    return []


def _strip_command_prefix(argv: Sequence[str]) -> list[str]:
    """Drop leading ``NAME=value`` words, an ``env`` wrapper and a tool runner.

    ``PYTHONPATH=. pytest tests/`` runs pytest. Dropping the whole statement
    because its first word is an assignment made the judge blind to it.
    ``uv run`` and ``uvx`` are the same blind spot in a uv-managed repository:
    the wrapped command is the test selection and is judged as written.
    """

    words = list(argv)
    if words and _unreadable_assignment(words[0]):
        return []
    while words:
        if _ASSIGNMENT.match(words[0]):
            words = words[1:]
        elif words[0] == "env":
            words = _drop_env_wrapper(words)
        elif words[0] == "uv" and len(words) > 1 and words[1] == "run":
            words = _drop_tool_run(words, 2)
        elif words[0] == "uvx":
            words = _drop_tool_run(words, 1)
        else:
            break
    return words


_PYTHON_FLAGS = frozenset({"-I", "-u", "-B", "-E", "-O", "-OO", "-s", "-S", "-q"})


def _python_arguments(args: Sequence[str]) -> bool:
    """True when ``args`` are a Python interpreter's: ``-m``/``-c`` or a .py."""

    words = list(args)
    while words and words[0] in _PYTHON_FLAGS:
        words = words[1:]
    if not words:
        return False
    first = words[0]
    return first in {"-m", "-c"} or first.endswith(".py")


_TEST_NAME = re.compile(
    r"(?:^|[^a-z])(?:test|tests|pytest|unittest|tox|nox)(?:[^a-z]|$)"
)


def _names_a_test(token: str) -> bool:
    """Whether a script's file name says it runs tests."""

    return bool(_TEST_NAME.search(Path(token).name.lower()))


def _retag(hit: _Hit, via: str) -> _Hit:
    if via == "sonar" and hit.code in {"FULL_PYTEST", "BOUNDED", "ZERO_TESTS"}:
        return _Hit("SONAR_PYTEST", hit.detail)
    if via == "make" and hit.code == "FULL_PYTEST":
        return _Hit("REPO_TEST_FULL", hit.detail)
    if via == "pre-commit" and hit.code == "FULL_PYTEST":
        return _Hit("PRE_COMMIT_PYTEST", hit.detail)
    if via == "pre-commit" and hit.code == "UNKNOWN_SCRIPT":
        return _Hit("PRE_COMMIT_PYTEST", hit.detail)
    return hit


def _classify_python(
    root: Path,
    argv: list[str],
    hits: list[_Hit],
    *,
    via: str,
    directory: str,
    depth: int,
    seen: set[str],
    test_recipe: bool = False,
    workspace: _Workspace | None = None,
) -> None:
    if "-c" in argv:
        return
    if "-m" in argv:
        module = argv[argv.index("-m") + 1] if argv.index("-m") + 1 < len(argv) else ""
        rest = argv[argv.index("-m") + 2 :]
        if module == "pytest":
            hits.append(_retag(_classify_pytest(root, rest, directory), via))
        elif module == "unittest":
            hits.append(_retag(_classify_unittest(root, rest, directory), via))
        return
    for arg in argv[1:]:
        if arg.startswith("-"):
            continue
        if arg.endswith(".py"):
            _follow_path(
                root,
                arg,
                hits,
                via=via,
                directory=directory,
                depth=depth,
                seen=seen,
                test_recipe=test_recipe,
                workspace=workspace,
            )
        return


def _classify_pytest(root: Path, args: Sequence[str], directory: str) -> _Hit:
    if any(arg in {"--collect-only", "--co"} for arg in args):
        # Collection lists the tests and runs none of them: not a suite run.
        return _Hit("COLLECT_ONLY", "pytest --collect-only runs no test")
    positionals: list[str] = []
    index = 0
    values = list(args)
    while index < len(values):
        token = values[index]
        if token in _PYTEST_FLAGS or re.fullmatch(r"-r[a-zA-Z]+", token):
            # -r takes its report characters attached (-rfEs): a report
            # option, never a selection.
            index += 1
            continue
        if token in _PYTEST_VALUE:
            if index + 1 >= len(values):
                return _Hit("UNKNOWN_SCRIPT", f"pytest option {token} has no value")
            index += 2
            continue
        if token.startswith("--") and "=" in token:
            index += 1
            continue
        if token.startswith("-"):
            return _Hit("UNKNOWN_SCRIPT", f"unclassified pytest option {token}")
        positionals.append(token)
        index += 1
    return _selection(root, positionals, directory, "pytest")


def _classify_unittest(root: Path, args: Sequence[str], directory: str) -> _Hit:
    values = list(args)
    if values and values[0] == "discover":
        return _classify_discover(root, values[1:], directory)
    positionals: list[str] = []
    index = 0
    while index < len(values):
        token = values[index]
        if token in _UNITTEST_FLAGS:
            index += 1
            continue
        if token in {"-k", "-p", "-s", "-t"}:
            if index + 1 >= len(values):
                return _Hit("UNKNOWN_SCRIPT", f"unittest option {token} has no value")
            index += 2
            continue
        if token.startswith("-"):
            return _Hit("UNKNOWN_SCRIPT", f"unclassified unittest option {token}")
        positionals.append(token)
        index += 1
    if not positionals:
        return _Hit("FULL_PYTEST", "unittest with no modules")
    paths = [_dotted_module(token) for token in positionals]
    return _selection(root, paths, directory, "unittest")


def _classify_discover(root: Path, args: Sequence[str], directory: str) -> _Hit:
    start = "."
    pattern = "test*.py"
    index = 0
    values = list(args)
    while index < len(values):
        token = values[index]
        if token in {"-s", "--start-directory"}:
            if index + 1 >= len(values):
                return _Hit("UNKNOWN_SCRIPT", "unittest discover missing directory")
            start = values[index + 1]
            index += 2
            continue
        if token in {"-p", "--pattern"}:
            if index + 1 >= len(values):
                return _Hit("UNKNOWN_SCRIPT", "unittest discover missing pattern")
            pattern = values[index + 1].strip("'\"")
            index += 2
            continue
        if token in {"-t", "--top-level-directory"}:
            index += 2
            continue
        if token in _UNITTEST_FLAGS:
            index += 1
            continue
        return _Hit("UNKNOWN_SCRIPT", f"unclassified discover option {token}")
    if _is_full_root(start):
        return _Hit("FULL_PYTEST", f"unittest discover {start}")
    path = _safe_path(root, start, directory)
    if path is None or not path.is_dir():
        return _Hit("ZERO_TESTS", f"missing discover directory {start}")
    matched = [
        item
        for item in path.glob(pattern)
        if item.is_file() and item.stat().st_size > 0
    ]
    if not matched:
        return _Hit("ZERO_TESTS", f"discover {start} selected nothing")
    return _Hit("BOUNDED", start)


def _selection(
    root: Path,
    positionals: Sequence[str],
    directory: str,
    kind: str,
) -> _Hit:
    if not positionals:
        return _Hit("FULL_PYTEST", f"{kind} with no paths")
    if any(_is_full_root(token) for token in positionals):
        return _Hit("FULL_PYTEST", f"{kind} {' '.join(positionals)}")
    if any("$" in token for token in positionals):
        return _Hit("UNKNOWN_SCRIPT", f"{kind} selection is not literal")
    existing = 0
    for token in positionals:
        path = _safe_path(root, token, directory)
        if path is None:
            return _Hit("UNKNOWN_SCRIPT", f"{kind} path {_ESCAPES}")
        if path.is_file() and path.stat().st_size > 0 and _file_is_test(path):
            existing += 1
        elif path.is_dir() and _directory_has_tests(path):
            existing += 1
    if existing == 0:
        return _Hit("ZERO_TESTS", f"{kind} selected nothing")
    return _Hit("BOUNDED", " ".join(positionals))


def _is_full_root(token: str) -> bool:
    normalized = token.replace("\\", "/").strip().rstrip("/")
    if normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized in _FULL_ROOTS


def _dotted_module(token: str) -> str:
    if "/" in token or token.endswith(".py"):
        return token
    if re.fullmatch(r"[A-Za-z_][\w.]*", token):
        return token.replace(".", "/") + ".py"
    return token


def _safe_path(root: Path, token: str, directory: str) -> Path | None:
    relative = token.strip().strip("'\"")
    if relative.startswith("/") or relative.startswith("~"):
        return None
    parts = Path(relative).parts
    if ".." in parts:
        return None
    base = root / directory if directory else root
    path = (base / relative).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        return None
    return path


def _missing_script_is_a_test(token: str) -> bool:
    name = Path(token).name
    if name.startswith("test_") or name.endswith("_test.py"):
        return True
    return token.endswith((".sh", ".bash"))


def _file_is_test(path: Path) -> bool:
    name = path.name
    if name.startswith("test_") or name.endswith("_test.py"):
        return True
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return False
    return "def test_" in text or "class Test" in text


def _directory_has_tests(path: Path) -> bool:
    for pattern in ("test_*.py", "*_test.py"):
        for item in path.rglob(pattern):
            if item.is_file() and item.stat().st_size > 0:
                return True
    return False


def _follow_shell(
    root: Path,
    argv: list[str],
    hits: list[_Hit],
    *,
    via: str,
    directory: str,
    depth: int,
    seen: set[str],
    test_recipe: bool = False,
    pinned: frozenset[str] = frozenset(),
    pins_allowed: bool = True,
    workspace: _Workspace | None = None,
) -> None:
    command = argv[0]
    args = argv[1:]
    if command in {"bash", "sh", "dash"}:
        while args and args[0].startswith("-") and args[0] != "-c":
            args = args[1:]
        if not args or args[0] == "-c":
            return
        _follow_path(
            root,
            args[0],
            hits,
            via=via,
            directory=directory,
            depth=depth,
            seen=seen,
            test_recipe=test_recipe,
            pinned=pinned,
            pins_allowed=pins_allowed,
            workspace=workspace,
        )
        return
    if len(args) < 1:
        hits.append(_Hit("UNKNOWN_SCRIPT", f"{command} has no script"))
        return
    _follow_path(
        root,
        args[0],
        hits,
        via=via,
        directory=directory,
        depth=depth,
        seen=seen,
        test_recipe=test_recipe,
        pinned=pinned,
        pins_allowed=pins_allowed,
        workspace=workspace,
    )


def _follow_path(
    root: Path,
    token: str,
    hits: list[_Hit],
    *,
    via: str,
    directory: str,
    depth: int,
    seen: set[str],
    test_recipe: bool = False,
    pinned: frozenset[str] = frozenset(),
    pins_allowed: bool = True,
    workspace: _Workspace | None = None,
) -> None:
    if "$" in token:
        # A script behind a variable (an external rail, a peer checkout) is
        # undecided only where it could be the suite: in a test recipe, or
        # when its name says test. A setup script elsewhere is not a test
        # command, as a missing docs script is not (#357).
        if test_recipe or _names_a_test(token):
            hits.append(_Hit("UNKNOWN_SCRIPT", f"unresolved script {token}"))
        return
    owner, inside = workspace.place(token) if workspace else (_UNPROVEN, "")
    if owner == _JUDGED:
        # The job's own checkout of this repository: the revision's own file.
        path = _safe_path(root, inside, "")
    else:
        path = _safe_path(root, token, directory)
    if path is None:
        # Outside the revision. Only a content-pinned tool outside a test
        # recipe is decided (see _ContentPins); anything else is unknown code.
        tool = not (test_recipe or _names_a_test(token))
        if tool and _escaping_word(token) in pinned:
            return
        hits.append(_Hit("UNKNOWN_SCRIPT", f"script {_ESCAPES} {token}"))
        return
    key = str(path)
    if key in seen:
        return
    if not path.is_file():
        if owner not in {_JUDGED, _UNPROVEN} and not test_recipe:
            hits.append(
                _Hit(
                    _EXTERNAL,
                    f"script {token} belongs to {owner}, which this job checks "
                    "out; it is judged there",
                )
            )
            return
        if test_recipe or _missing_script_is_a_test(token):
            hits.append(_Hit("UNKNOWN_SCRIPT", f"missing script {token}"))
        return
    seen.add(key)
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        _scan_python(root, text, hits, via=via, directory=directory)
        return
    _scan_shell(
        root,
        text,
        hits,
        via=via,
        directory=directory,
        depth=depth + 1,
        seen=seen,
        pins_allowed=pins_allowed,
        workspace=workspace,
    )


def _scan_python(
    root: Path,
    source: str,
    hits: list[_Hit],
    *,
    via: str,
    directory: str,
) -> None:
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        hits.append(_Hit("UNKNOWN_SCRIPT", f"python script does not parse: {error}"))
        return
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in {"eval", "exec"}:
            hits.append(_Hit("UNKNOWN_SCRIPT", "python eval/exec is unresolved"))
            return
        for constant in _call_strings(node):
            if _looks_like_test_command(constant):
                _scan_shell(
                    root,
                    constant,
                    hits,
                    via=via,
                    directory=directory,
                    depth=1,
                    seen=set(),
                )


def _looks_like_test_command(constant: str) -> bool:
    pieces = re.split(r"(?:&&|\|\||;|\n)", constant)
    for piece in pieces:
        text = piece.strip()
        if re.match(r"^(?:pytest|py\.test)(?:\s|$)", text):
            return True
        if re.match(r"^python[0-9.]*\s+-m\s+(?:pytest|unittest)(?:\s|$)", text):
            return True
        if re.match(
            r"^make\s+(?:test-fast|test|repo-test-fast|repo-test|test-deep)(?:\s|$)",
            text,
        ):
            return True
    return False


_DOCUMENTATION_KEYWORDS = frozenset({"help", "description", "epilog", "usage"})


def _call_strings(node: ast.Call) -> list[str]:
    found: list[str] = []
    # help=/description=/epilog=/usage= text documents a command line; it is
    # never run (argparse `help="pytest args after --"`).
    keywords = [
        keyword.value
        for keyword in node.keywords
        if keyword.arg not in _DOCUMENTATION_KEYWORDS
    ]
    for item in list(node.args) + keywords:
        if isinstance(item, ast.Constant) and isinstance(item.value, str):
            found.append(item.value)
    return found


def _classify_make(
    root: Path,
    args: list[str],
    hits: list[_Hit],
    directory: str,
) -> None:
    targets: list[str] = []
    index = 0
    while index < len(args):
        token = args[index]
        if token in {"-C", "-f", "--file", "--makefile"}:
            hits.append(_Hit("UNKNOWN_SCRIPT", f"make {token} is unresolved"))
            return
        if token.startswith("-"):
            index += 1
            continue
        targets.append(token)
        index += 1
    if not targets:
        targets = ["test"]
    for target in targets:
        if target in {"test", "test-fast", "repo-test", "test-deep"}:
            _walk_make_target(root, target, hits, directory, set())
        elif target.startswith("repo-"):
            _walk_make_target(root, target, hits, directory, set())


_CONTRACT = Path(".l9/repo-workflow.json")
_FAST_TEST_FACADES = frozenset({"make-v2"})


def _contract_document(root: Path) -> object:
    """The parsed contract, ``None`` when absent; unreadable is a parse error."""

    path = root / _CONTRACT
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise GuardParseError(f"unreadable {_CONTRACT}: {error}") from error


def required_test_phase(root: Path) -> str:
    """The make phase the required workflow runs on a judged event.

    make-v2 declares ``test-fast``; make-v1, a V1 contract and a repository
    with no contract run ``test``. A contract the judge cannot read is a
    ``GuardParseError``: the judge never guesses which phase runs.
    """

    data = _contract_document(root)
    if isinstance(data, dict) and data.get("facade") in _FAST_TEST_FACADES:
        return "test-fast"
    return "test"


def required_test_budget(root: Path) -> tuple[int | None, _Hit | None]:
    """The declared ``pr_test_budget_seconds`` and, when invalid, its finding.

    Returns ``(None, None)`` when the contract declares no budget,
    ``(seconds, None)`` for a valid one and ``(None, hit)`` for any other
    value: an integer (never a bool) from 1 to the ceiling, else
    ``UNKNOWN_SCRIPT`` naming the value. Unreadable is a ``GuardParseError``.

    Only an ``l9.repo-execution/v2`` contract can declare a budget: it is the
    only one whose phase the required workflow runs under the timer. The key
    in a V1, schema-less or other-schema document is not a declaration and the
    judgement is the one without it.
    """

    data = _contract_document(root)
    if (
        not isinstance(data, dict)
        or data.get("schema") != _V2_SCHEMA
        or _BUDGET_KEY not in data
    ):
        return None, None
    value = data[_BUDGET_KEY]
    if type(value) is int and 1 <= value <= PR_TEST_BUDGET_CEILING_SECONDS:
        return value, None
    return None, _Hit(
        "UNKNOWN_SCRIPT",
        f"{_BUDGET_KEY} must be an integer from 1 to "
        f"{PR_TEST_BUDGET_CEILING_SECONDS}: {json.dumps(value)}",
    )


def _is_scope_mode(value: object) -> bool:
    """A mode is one of the three strings. The type is checked first: a list or
    an object is unhashable, and a bare membership test raises on it instead of
    refusing the policy (F-690-6)."""

    return isinstance(value, str) and value in _SCOPE_MODES


#: A repository's own, lower limits for its pull-request tests and Core's for each
#: (``TEST_LIMITS`` of ``run-repository-verification/run.py``; a test binds the two).
_TEST_LIMITS = {
    "test_ceiling_seconds": PR_TEST_BUDGET_CEILING_SECONDS,
    "test_file_limit": 40,
}


def _are_test_limits(entry: Mapping[str, object]) -> bool:
    """Each limit is a whole number from 1 to Core's own, or absent. It bounds how much a
    run does and waives nothing here."""

    values = [(entry.get(key, most), most) for key, most in _TEST_LIMITS.items()]
    return all(type(value) is int and 1 <= value <= most for value, most in values)


def scope_mode(repository: str, policy: Path | None = None) -> str | None:
    """The repository's mode in Core's scope policy; ``None`` when unreadable.

    The shape is checked as strictly as the required workflow checks it
    (``run-repository-verification`` ``test_scope_mode``). An unlisted
    repository takes ``default_mode`` (``off`` when absent, CI-TEST-SCOPE);
    an empty identity and a set kill switch are ``off``.
    """

    path = SCOPE_POLICY if policy is None else policy
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(data, dict)
        or not (
            {"schema", "kill_switch", "repositories"}
            <= set(data)
            <= {"schema", "kill_switch", "default_mode", "test_phase", "repositories"}
        )
        or data.get("test_phase", "pull_request") not in ("pull_request", "nightly")
        or data["schema"] != _SCOPE_SCHEMA
        or not isinstance(data["kill_switch"], bool)
        or not _is_scope_mode(data.get("default_mode", "off"))
        or not isinstance(data["repositories"], dict)
    ):
        return None
    mode = str(data.get("default_mode", "off")) if repository else "off"
    for name, entry in data["repositories"].items():
        if (
            not isinstance(entry, dict)
            # `relaxed` (shadow | on) is the action's setting for the relaxed
            # selection (CI-SELECTIVE-REUSE L1). The budget keys on the mode
            # alone, so the judge only has to accept the key the action reads.
            or not {"mode"}
            <= set(entry)
            <= {
                "mode",
                "relaxed",
                "full_suite",
                "test_phase",
                "unrun_changed_tests",
                *_TEST_LIMITS,
            }
            or entry.get("unrun_changed_tests", "named") not in ("named", "red")
            or not _are_test_limits(entry)
            or not _is_scope_mode(entry["mode"])
            or entry.get("relaxed", "shadow") not in ("shadow", "on")
            or entry.get("full_suite", "merge_group") not in ("merge_group", "nightly")
            or entry.get("test_phase", "pull_request") != "pull_request"
        ):
            return None
        if repository and name.casefold() == repository.casefold():
            mode = str(entry["mode"])
    return "off" if data["kill_switch"] else mode


def budget_waives(repository: str) -> bool:
    """Whether a declared budget may replace the phase's findings (CI-LAT-2)."""

    return scope_mode(repository) in {"off", "shadow"}


_EXPENSE_PHASES = ("setup", "validate", "check")
_PHASE_TEST_CODES = frozenset(
    {
        "FULL_PYTEST",
        "REPO_TEST_FULL",
        "BOUNDED",
        "ZERO_TESTS",
        "COLLECT_ONLY",
        "PRE_COMMIT_PYTEST",
        "SONAR_PYTEST",
    }
)
# Bounded work in setup, validate, or check is detected and attributed. It
# must not become the required phase's passing selection, and it must not
# waive a zero-test required phase.
_PHASE_TEST_WORK = "PHASE_TEST_WORK"


def _is_phase_test_work(hit: _Hit) -> bool:
    """Whether a finding is pytest or unittest work, not structural validation."""

    if hit.code in _PHASE_TEST_CODES:
        return True
    if hit.code != "UNKNOWN_SCRIPT":
        return False
    text = hit.detail.lower()
    return "pytest" in text or "unittest" in text or "discover" in text


def _walk_expense_phases(root: Path, hits: list[_Hit]) -> None:
    """Detect pytest and unittest work in setup, validate, and check.

    Findings are attributed to the phase that runs them. This walk does not
    apply ``pr_test_budget_seconds`` and does not add a phase timeout.
    Structural validation that runs no pytest or unittest stays unclassified
    and accepted. A missing phase target is left alone: those phases are not
    the required test phase.
    """

    makefile = root / "Makefile"
    if not makefile.is_file():
        return
    try:
        targets, _variables = _parse_make_tree(makefile)
    except GuardParseError:
        return
    for phase in _EXPENSE_PHASES:
        if phase not in targets:
            continue
        found: list[_Hit] = []
        _walk_make_target(root, phase, found, "", set())
        for hit in found:
            if not _is_phase_test_work(hit):
                continue
            detail = f"phase {phase}: {hit.detail}"
            if hit.code in {"BOUNDED", "COLLECT_ONLY"}:
                hits.append(
                    replace(hit, code=_PHASE_TEST_WORK, detail=f"{hit.code} {detail}")
                )
            else:
                hits.append(replace(hit, detail=detail))


#: CI-TEST-SCOPE: the events on which ``run-repository-verification`` scopes
#: the required phase's pytest (``TEST_SCOPE_EVENTS`` less its
#: ``FULL_SUITE_EVENTS``). A merge group runs the whole suite on purpose.
_CORE_SCOPED_EVENTS = frozenset({"pull_request"})
_CORE_SCOPED = "scoped by Core on a pull request (PR-TEST-SCOPE)"
#: The events on which ``run-repository-verification`` runs the whole suite of
#: an ``on`` repository on purpose (its ``FULL_SUITE_EVENTS``; ``merge`` is the
#: judge's event class for a merge group).
_CORE_FULL_SUITE_EVENTS = frozenset({"merge_group", "merge"})
_CORE_FULL_SUITE = "the whole suite Core runs in the merge queue (CI-TEST-SCOPE)"

#: The path of the scope policy that the *pinned* ``run-repository-verification``
#: reads (F-690-3). This module is read at ``workflow_sha``; the action that
#: runs the phase is the revision ``org-ci.yml`` pins, with its own copy of
#: ``.l9/pr-test-scope.json``, and the two can disagree until the pins advance
#: (AGENTS.md §16). The judge step exports the pinned copy's path here. Unset,
#: or a file that is absent or malformed, is no evidence.
PINNED_SCOPE_POLICY_ENV = "L9_PINNED_SCOPE_POLICY"


def nightly_full_suite(repository: str, policy: Path | None = None) -> bool:
    """Whether the policy moves the repository's whole suite to nightly
    (``full_suite: nightly``, founder decision D6); ``False`` when unreadable."""

    if scope_mode(repository, policy) is None:
        return False
    path = SCOPE_POLICY if policy is None else policy
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["kill_switch"] or not repository:
        return False
    for name, entry in data["repositories"].items():
        if name.casefold() == repository.casefold():
            return entry["mode"] == "on" and entry.get("full_suite") == "nightly"
    return False


def test_phase_nightly(policy: Path | None = None) -> bool:
    """Whether the policy leaves every judged event's test phase to the nightly
    full suite (``test_phase: nightly``, TEST-NIGHTLY); ``False`` when unreadable."""

    if scope_mode("", policy) is None:
        return False
    path = SCOPE_POLICY if policy is None else policy
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("test_phase") == "nightly"


def tests_on_pull_request(repository: str, policy: Path | None = None) -> bool:
    """Whether the policy brings the test phase back, scoped, on the repository's
    pull requests (``mode: on`` with ``test_phase: pull_request``,
    CI-SELECTIVE-ACTIVATION-01); ``False`` when unreadable or killed."""

    if not repository or scope_mode(repository, policy) != "on":
        return False
    path = SCOPE_POLICY if policy is None else policy
    data = json.loads(path.read_text(encoding="utf-8"))
    return any(
        entry.get("test_phase") == "pull_request"
        for name, entry in data["repositories"].items()
        if name.casefold() == repository.casefold()
    )


def core_defers_test_phase(event: str) -> bool:
    """Whether the required workflow runs no make test phase on this event.

    TEST-NIGHTLY (founder decision 2026-12-21, docs/test-phase-nightly.md):
    both readings, this module's policy and the pinned action's, say
    ``test_phase: nightly`` (F-690-3: either alone is not enough, because the
    pinned action is what runs the phase). Then on every judged event
    ``run-repository-verification`` runs ``setup validate check`` only. Where
    either reading brings a pull request's test phase back
    (``tests_on_pull_request``), the phase is judged.
    """

    raw = os.environ.get(PINNED_SCOPE_POLICY_ENV, "").strip()
    if (
        event not in JUDGED_EVENTS
        or not raw
        or not test_phase_nightly()
        or not test_phase_nightly(Path(raw))
    ):
        return False
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    return event != "pull_request" or not (
        tests_on_pull_request(repository)
        or tests_on_pull_request(repository, Path(raw))
    )


def _merge_group_scoped() -> bool:
    """Both readings, this module's and the pinned action's, move the whole
    suite to nightly. Either alone is not enough (F-690-3)."""

    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    raw = os.environ.get(PINNED_SCOPE_POLICY_ENV, "").strip()
    return (
        bool(raw)
        and nightly_full_suite(repository)
        and nightly_full_suite(repository, Path(raw))
    )


def pinned_scope_mode(repository: str) -> str | None:
    """The repository's mode in the pinned action's policy; ``None`` unknown."""

    raw = os.environ.get(PINNED_SCOPE_POLICY_ENV, "").strip()
    if not raw:
        return None
    return scope_mode(repository, Path(raw))


def _core_owns_selection(root: Path) -> bool:
    """Whether Core, not the consumer, selects the required phase's pytest.

    True only when both readings say ``on`` for ``GITHUB_REPOSITORY`` and the
    contract is ``l9.repo-execution/v2`` (``run_v2`` is the only path that
    scopes): this module's own policy, and the policy of the action revision
    that actually runs the phase (``pinned_scope_mode``). Accepting on this
    module's reading alone passed an unbounded whole-tree phase wherever the
    pinned action did not scope it yet (F-690-3). Anything that cannot be
    established is ``False`` and the phase is judged as before.
    """

    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if scope_mode(repository) != "on" or pinned_scope_mode(repository) != "on":
        return False
    try:
        data = _contract_document(root)
    except GuardParseError:
        return False
    return isinstance(data, dict) and data.get("schema") == _V2_SCHEMA


def core_scopes_phase(root: Path, event: str) -> bool:
    """Whether Core scopes the required phase's pytest on this event.

    True only for a ``pull_request`` where Core owns the selection
    (``_core_owns_selection``): ``run-repository-verification`` scopes the
    final phase only there.
    """

    if event in _CORE_FULL_SUITE_EVENTS:
        return _core_owns_selection(root) and _merge_group_scoped()
    return event in _CORE_SCOPED_EVENTS and _core_owns_selection(root)


def core_runs_full_suite(root: Path, event: str) -> bool:
    """Whether Core runs the repository's whole suite on this event on purpose.

    True only for a merge group where Core owns the selection. There
    ``run-repository-verification`` runs the facade's ``test`` (every test,
    unbudgeted) and not the required phase, so a whole-tree pytest in that
    phase is not pull-request expense: refusing it ejected from the queue a
    tree the judge had passed on its pull request (F-690-4).
    """

    return (
        event in _CORE_FULL_SUITE_EVENTS
        and _core_owns_selection(root)
        and not _merge_group_scoped()
    )


def _is_whole_pytest(hit: _Hit) -> bool:
    """A whole-tree pytest run (``tests``, ``.``, no paths) the phase reaches."""

    return hit.code in {"FULL_PYTEST", "REPO_TEST_FULL"} and (
        hit.detail == "pytest" or hit.detail.startswith("pytest ")
    )


def _walk_scoped_phase(
    root: Path,
    phase: str,
    targets: Mapping[str, _Target],
    hits: list[_Hit],
    reason: str = _CORE_SCOPED,
) -> None:
    """The required phase when Core scopes it (CI-TEST-SCOPE).

    Core runs that phase's pytest on the test files the change can affect
    (``PYTEST_ADDOPTS``, ``docs/pr-test-scope.md``), and runs the whole suite
    in the merge queue and nightly. A whole-tree pytest selection in the phase
    is therefore Core's candidate set, not a whole suite on a pull request:
    each one is replaced by one passing ``BOUNDED`` naming the scope. Every
    other finding of the phase keeps its verdict: a unittest or Node whole
    suite (Core scopes pytest only), a script the judge cannot classify, a
    pre-commit pytest, code that leaves the revision.
    """

    walked: list[_Hit] = []
    _walk_make_target(root, phase, walked, "", set())
    scoped = [hit for hit in walked if _is_whole_pytest(hit)]
    hits.extend(hit for hit in walked if not _is_whole_pytest(hit))
    if scoped:
        selections = "; ".join(dict.fromkeys(hit.detail for hit in scoped))
        hits.append(_Hit("BOUNDED", f"make {phase} {selections} {reason}"))
    elif not walked:
        recipe = _first_recipe_line(targets, phase, set())
        if recipe is not None:
            hits.append(
                _Hit(
                    "UNKNOWN_SCRIPT",
                    f"make {phase} runs no command the judge can classify: {recipe}",
                )
            )


def _walk_make_test(root: Path, hits: list[_Hit], event: str = "") -> None:
    makefile = root / "Makefile"
    if not makefile.is_file():
        return
    _walk_expense_phases(root, hits)
    if core_defers_test_phase(event):
        # TEST-NIGHTLY: the phase does not run on this event, so it is not
        # pull-request expense. The phases that do run were walked above, and
        # every consumer workflow is still judged.
        hits.append(
            _Hit(
                _NIGHTLY,
                "the required check runs no test phase on this event; "
                "the nightly full suite runs it (TEST-NIGHTLY)",
            )
        )
        return
    phase = required_test_phase(root)
    budget, invalid = required_test_budget(root)
    if budget is not None and not budget_waives(
        os.environ.get("GITHUB_REPOSITORY", "").strip()
    ):
        # CI-LAT-2: a scoped repository's budget bounds only a scoped run; a
        # full selection runs unbudgeted, so it must be judged on its own.
        budget = None
    if invalid is not None:
        hits.append(invalid)
    try:
        targets, _variables = _parse_make_tree(makefile)
    except GuardParseError as error:
        hits.append(_Hit("UNKNOWN_SCRIPT", str(error)))
        return
    if phase not in targets:
        if phase != "test":
            # make-v2 declares test-fast; a facade without it is not judged
            # as if it ran nothing.
            hits.append(_Hit("UNKNOWN_SCRIPT", f"make target {phase} is absent"))
        # A Makefile that does not define test has no make test suite. An
        # explicit `make test` in a workflow still fails closed below.
        return
    if budget is not None:
        _walk_budgeted_phase(root, phase, budget, hits)
        return
    if core_scopes_phase(root, event):
        _walk_scoped_phase(root, phase, targets, hits)
        return
    if core_runs_full_suite(root, event):
        _walk_scoped_phase(root, phase, targets, hits, _CORE_FULL_SUITE)
        return
    before = len(hits)
    _walk_make_target(root, phase, hits, "", set())
    if len(hits) == before:
        recipe = _first_recipe_line(targets, phase, set())
        if recipe is not None:
            # make runs something, and nothing in it classified. That is an
            # undecided suite, not zero tests.
            hits.append(
                _Hit(
                    "UNKNOWN_SCRIPT",
                    f"make {phase} runs no command the judge can classify: {recipe}",
                )
            )


def _walk_budgeted_phase(root: Path, phase: str, budget: int, hits: list[_Hit]) -> None:
    """The required phase under a declared budget: one ``BUDGETED_FULL``.

    The phase is still walked, so a file the walk cannot parse still fails the
    whole judgement. Two kinds of finding keep their verdict: a pre-commit
    finding the phase reaches, and code the judge cannot place inside the
    revision (a relative path or a symlink that leaves it, or a node script or
    vitest config it cannot find there), because a budget bounds how
    long the phase runs, never where its code comes from. Every other finding
    of the phase is what the budget accepts: the required workflow bounds it
    by time, not by selection.
    """

    walked: list[_Hit] = []
    _walk_make_target(root, phase, walked, "", set())
    hits.extend(hit for hit in walked if _keeps_verdict_under_budget(hit, root))
    hits.extend(_provenance_hits(root, phase))
    # A make recipe the phase runs may come from a makefile included from
    # outside the revision; the walk reads it like any other, so name it here.
    read: list[Path] = []
    _parse_make_tree(root / "Makefile", read)
    inside = root.resolve()
    for makefile in dict.fromkeys(read):
        if not makefile.is_relative_to(inside):
            hits.append(
                _Hit(
                    "UNKNOWN_SCRIPT",
                    f"makefile {os.path.relpath(makefile, inside)} {_ESCAPES}",
                )
            )
    hits.append(
        _Hit(
            "BUDGETED_FULL",
            f"make {phase} runs under {_BUDGET_KEY}={budget}",
            selection=f"budgeted:{phase}:{budget}s",
        )
    )


def _keeps_verdict_under_budget(hit: _Hit, root: Path) -> bool:
    """A finding of the budgeted phase that the budget does not absorb.

    "escapes the revision" is always kept. "is not in the revision" (a node
    script or vitest config the judge cannot find) is kept only when its path
    provably leaves the revision; a path rooted at a variable other than HOME
    is undecidable and is phase content under a budget.
    """

    if hit.code == "PRE_COMMIT_PYTEST":
        return True
    if hit.code != "UNKNOWN_SCRIPT":
        return False
    if _ESCAPES in hit.detail:
        return True
    if not hit.detail.endswith(_NOT_IN_REVISION):
        return False
    named = hit.detail[: -len(_NOT_IN_REVISION)].split()
    path = named[-1].strip("'\"").replace("$$", "$") if named else ""
    return _leaves_revision(path, "", root)


# ── Provenance under a budget ───────────────────────────────────────────────
# A budget bounds how long the required phase runs, never where its code comes
# from. Under a budget the phase's recipes (its target and every make target
# they reach), the shell functions of the makefiles it reads, and the shell
# scripts they run are read once more for code that is run or loaded from
# provably outside the revision: an absolute path, a home-rooted path, a
# literal `..` past it or a symlink leaving it; code fetched by git or
# downloaded; code piped or found into a shell. Each keeps a failing
# UNKNOWN_SCRIPT. A path rooted at any other variable is undecidable and is
# accepted as phase content. This runs only under a budget, so the judge's
# output without one is unchanged.
_PROVENANCE_DEPTH = 8
_SHELL_NAMES = frozenset({"bash", "sh", "dash", "zsh", "ksh"})
_INTERPRETERS = frozenset(
    {"python", "python3", "node", "perl", "ruby", "php", "pwsh", *_SHELL_NAMES}
)
_COMPOUND_WORDS = frozenset(
    {"do", "then", "else", "if", "elif", "while", "until", "!", "{", "(", "time"}
)
# Wrappers that run the command after them; each maps to the options that take
# a value, and how many leading operands belong to the wrapper itself.
_WRAPPERS: Mapping[str, tuple[frozenset[str], int]] = {
    "sudo": (frozenset({"-u", "-g", "-C", "-h", "-p", "-U", "-r", "-t"}), 0),
    "nohup": (frozenset(), 0),
    "exec": (frozenset({"-a"}), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "ionice": (frozenset({"-c", "-n", "-p", "-P", "-u"}), 0),
    "stdbuf": (frozenset({"-i", "-o", "-e"}), 0),
    "timeout": (frozenset({"-s", "--signal", "-k", "--kill-after"}), 1),
    "setsid": (frozenset(), 0),
    "chrt": (frozenset(), 1),
    "taskset": (frozenset(), 1),
}
# Git subcommands that bring code that is not in the revision.
_GIT_FETCHES = frozenset({"clone", "submodule", "fetch", "pull"})
_DOWNLOADERS = frozenset({"curl", "wget"})
# Test runners whose path options choose what runs, and the launchers that
# run them (npx vitest, pnpm exec jest, yarn vitest, bunx vitest, npm exec --).
# Test runners whose path options choose what runs or loads, each with those
# options (`--opt value`, `--opt=value`; short `-o value`).
_PYTEST_PATH_OPTIONS = frozenset({"-c", "--config-file", "--rootdir", "--confcutdir"})
_RUNNER_PATH_OPTIONS: Mapping[str, frozenset[str]] = {
    **dict.fromkeys(_PYTEST_COMMANDS, _PYTEST_PATH_OPTIONS),
    "unittest": frozenset({"-s", "-t", "--start-directory", "--top-level-directory"}),
    "vitest": frozenset({"--config", "-c", "--dir", "--root", "-r"}),
    "jest": frozenset({"--config", "-c", "--rootDir", "--roots"}),
    "mocha": frozenset({"--config", "-r", "--require", "--file"}),
    "node": frozenset({"--require", "-r", "--import"}),
    "playwright": frozenset({"--config", "-c"}),
    "cypress": frozenset({"--config-file", "-C", "--project", "-P"}),
    "tsx": frozenset({"--tsconfig", "--require", "-r", "--import"}),
}
_RUNNER_LAUNCHERS = frozenset(
    {"npx", "bunx", "pnpx", "pnpm", "yarn", "npm", "uv", "uvx", "poetry", "pdm"}
    | {"hatch", "pipx", "pipenv", "coverage"}
)
# Words a launcher takes before the runner it runs (`uv run`, `pnpm exec`).
_LAUNCHER_VERBS = frozenset({"exec", "dlx", "run", "--"})
# A path rooted at the home directory: ~, $HOME, ${HOME} or $(HOME). Any
# other variable root is undecidable, so it is accepted as phase content.
_HOME_ROOTED = re.compile(r"^(?:~|\$(?:HOME|\{HOME\}|\(HOME\)))(?:/|$)")
_MAKE_WORDS = frozenset({"make", "gmake", "$(MAKE)", "${MAKE}", "$MAKE"})
# A pipe into a bare shell: whatever flows down the pipe is run as code.
_PIPE_INTO_SHELL = re.compile(
    r"\|\s*(?:sudo(?:\s+-\S+)*\s+)?(?:env\s+)?(?:ba|da|z|k)?sh\b\s*(?:-s\b)?\s*"
    r"(?:$|[;&|)])"
)
# Fetch-and-execute: a download piped (through any stages) into, substituted
# into, or evaluated by an interpreter.
_FETCH_EXECUTE = re.compile(
    r"\b(?:curl|wget)\b.*\|\s*(?:sudo(?:\s+-\S+)*\s+)?(?:env\s+)?"
    r"(?:(?:ba|da|z|k)?sh|python3?|node|perl|ruby)\b|<\(\s*(?:curl|wget)\b|"
    r"\beval\b[^;&|]*\$\(\s*(?:curl|wget)\b"
)
# A quoted literal inside interpreter code (`python3 -c "...'/abs/x.py'..."`).
_QUOTED_LITERAL = re.compile(r"""'([^']*)'|"([^"]*)\"""")
# A download command word, for the backtick-substitution scan below.
_BACKTICK_DOWNLOAD = re.compile(r"\b(?:curl|wget)\b")
_MAKE_SHELL_CALL = "$(shell "
_MAKE_VARIABLE_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-"
)


def _provenance_hits(root: Path, phase: str) -> list[_Hit]:
    """Commands of the budgeted phase that run or load code from outside it."""

    return _ProvenanceScan(root).run(phase)


_MAKE_PLACE_OPTIONS = ("-C", "--directory", "-f", "--file", "--makefile")


def _make_option_value(words: list[str], index: int) -> tuple[str, str, int] | None:
    """``(option, value, words consumed)`` when ``words[index]`` places make."""

    word = words[index]
    for option in _MAKE_PLACE_OPTIONS:
        if word == option and index + 1 < len(words):
            return option, words[index + 1], 2
        if option.startswith("--") and word.startswith(option + "="):
            return option, word.split("=", 1)[1], 1
        if len(option) == 2 and word.startswith(option) and len(word) > 2:
            return option, word[2:], 1
    return None


def _unwrap(words: list[str]) -> list[str]:
    """Drop one wrapper (``timeout 60``, ``nice -n 5``, ``sudo -E``) and its
    own options and operands, leaving the command it runs."""

    value_options, operands = _WRAPPERS[words[0]]
    rest = words[1:]
    while rest and rest[0].startswith("-") and rest[0] != "--":
        rest = rest[2:] if rest[0] in value_options else rest[1:]
    if rest and rest[0] == "--":
        rest = rest[1:]
    return rest[operands:]


def _provenance_command(words: list[str]) -> list[str]:
    """Drop compound keywords, subshell parentheses, wrappers, make recipe
    prefixes (``@ - +``) and environment assignments before the command."""

    while words:
        head = words[0]
        if head in _COMPOUND_WORDS:
            words = words[1:]
        elif head in _WRAPPERS:
            words = _unwrap(words)
        elif head.startswith("(") and head != "(":
            words = [head.lstrip("("), *words[1:]]
        elif head != "-" and head.lstrip("@-+") != head:
            words = [head.lstrip("@-+"), *words[1:]]
        elif _ASSIGNMENT.match(head):
            words = words[1:]
        else:
            break
    return words


def _operands(words: list[str]) -> list[str]:
    return [word for word in words if not word.startswith("-")]


def _make_shell_calls(text: str) -> list[str]:
    """Every ``$(shell ...)`` body and ``VAR != ...`` command in a makefile."""

    calls: list[str] = []
    start = text.find(_MAKE_SHELL_CALL)
    while start != -1:
        depth = 0
        for index in range(start + 1, len(text)):
            depth += {"(": 1, ")": -1}.get(text[index], 0)
            if depth == 0:
                calls.append(text[start + len(_MAKE_SHELL_CALL) : index])
                break
        start = text.find(_MAKE_SHELL_CALL, start + 1)
    for line in text.splitlines():
        name, separator, command = line.strip().partition("!=")
        name = name.strip()
        if separator and name and set(name) <= _MAKE_VARIABLE_CHARS:
            calls.append(command.strip())
    return calls


_LEX_NORMAL = "normal"
_LEX_SINGLE = "single-quote"
_LEX_DOUBLE = "double-quote"
_LEX_ANSI_C = "ansi-c"
# Characters after ``\`` that stay escaped inside double quotes (POSIX).
_DOUBLE_QUOTE_ESCAPES = frozenset('"\\$')


# Characters after a backslash that stay escaped inside a backtick body (bash).
_BACKTICK_BODY_ESCAPES = frozenset("`\\$")


def _backtick_body(line: str, start: int) -> tuple[str, int] | None:
    """``(body, closing index)`` of the backtick substitution opened at
    ``start - 1``, or ``None`` when the line never closes it.

    Inside backticks a backslash keeps its literal meaning except before a
    backtick, a backslash or ``$`` (bash, "Command Substitution"); those two
    characters stand for the second one. The body ends at the first backtick
    that is not escaped, so a backslash-backtick pair inside it opens or
    closes a nested substitution. The returned body is the text the subshell
    parses, escapes removed.
    """

    body: list[str] = []
    index = start
    while index < len(line):
        char = line[index]
        following = line[index + 1 : index + 2]
        if char == "\\" and following in _BACKTICK_BODY_ESCAPES:
            body.append(following)
            index += 2
            continue
        if char == "`":
            return "".join(body), index
        body.append(char)
        index += 1
    return None


def _backtick_substitutions(line: str) -> list[str]:
    """The body of every backtick command substitution in ``line``.

    One left-to-right lexer over the bash recipe shell the consumer facades
    declare (``tools/l9_repo/facades/make-v1.mk``, ``make-v2.mk``), following
    POSIX.1-2024 quoting. The context stack starts at NORMAL; ``$(`` pushes a
    NORMAL context, so quotes inside a command substitution open fresh spans
    even inside double quotes. ``$`` is always read together with its next
    character as one unit: ``$$`` (the PID) can never become the ``$`` of a
    ``$'``.

    ===============  ========================  ===============================
    state            input                     action
    ===============  ========================  ===============================
    NORMAL           ``'``                     push SINGLE
    NORMAL           ``"``                     push DOUBLE
    NORMAL           ``$'``                    push ANSI-C
    NORMAL           ``$"``                    push DOUBLE (locale string)
    NORMAL           backslash + any char      BACKSLASH: both literal
    NORMAL in $(..)  ``(`` / ``)``             nest / unnest; pop at depth 0
    DOUBLE           ``"``                     pop
    DOUBLE           backslash + ``"`` ``\\``  BACKSLASH: both literal
                     or ``$``
    DOUBLE           backslash + other char    the backslash alone is literal
    DOUBLE           ``$'`` / ``$"``           ``$`` literal; next char re-read
    NORMAL, DOUBLE   ``$$`` / ``${``           one unit, nothing pushed
    NORMAL, DOUBLE   ``$(``                    push NORMAL (substitution)
    NORMAL, DOUBLE   backtick                  record body up to the next
                                               unescaped backtick, then lex
                                               the body for nested ones
    NORMAL, DOUBLE   backslash + backtick      read as a backtick (fail-closed)
    SINGLE           ``'``                     pop; all else literal
    ANSI-C           backslash + any char      BACKSLASH: both literal
    ANSI-C           ``'``                     pop; all else literal
    ===============  ========================  ===============================

    Backticks are literal inside SINGLE and ANSI-C. An escaped backtick in
    NORMAL or DOUBLE is still read as a substitution: this scan only runs on
    an ``eval`` line, and ``eval`` re-parses its words, so an escaped backtick
    handed to ``eval`` runs its body. Where the lexer is unsure it reads more
    as code, never less: over-matching fails closed. Inside a backtick body
    a backslash-backtick pair is a nested backtick, so the body runs to the
    first unescaped backtick and is lexed again for the substitutions it
    holds; a backtick the line never closes makes the rest of the line its
    body. A line that ends inside an open quote or substitution is one the
    lexer cannot model, so every backtick pair on it counts.
    """

    bodies: list[str] = []
    stack = [_LEX_NORMAL]
    depths = [0]
    index = 0
    while index < len(line):
        state = stack[-1]
        char = line[index]
        following = line[index + 1 : index + 2]
        if state in {_LEX_SINGLE, _LEX_ANSI_C}:
            if state == _LEX_ANSI_C and char == "\\":
                index += 2
                continue
            if char == "'":
                stack.pop()
                depths.pop()
            index += 1
            continue
        if char == "\\":
            if following == "`":
                index += 1
            elif state == _LEX_NORMAL or following in _DOUBLE_QUOTE_ESCAPES:
                index += 2
            else:
                index += 1
            continue
        if char == "`":
            closed = _backtick_body(line, index + 1)
            if closed is None:
                # No closing backtick the shell would accept: the lexer cannot
                # tell where this substitution ends. Fail closed: the rest of
                # the line counts as its body.
                bodies.append(line[index + 1 :])
                break
            body, end = closed
            bodies.append(body)
            # The body is itself a script the subshell parses, so a nested
            # (escaped) backtick inside it is a substitution of its own.
            bodies.extend(_backtick_substitutions(body))
            index = end + 1
            continue
        if char == "$":
            if following == "(":
                stack.append(_LEX_NORMAL)
                depths.append(0)
            elif state == _LEX_NORMAL and following == "'":
                stack.append(_LEX_ANSI_C)
                depths.append(0)
            elif state == _LEX_NORMAL and following == '"':
                stack.append(_LEX_DOUBLE)
                depths.append(0)
            elif following not in {"$", "{"}:
                index += 1
                continue
            index += 2
            continue
        if state == _LEX_DOUBLE:
            if char == '"':
                stack.pop()
                depths.pop()
        elif char in {"'", '"'}:
            stack.append(_LEX_SINGLE if char == "'" else _LEX_DOUBLE)
            depths.append(0)
        elif char == "(" and len(stack) > 1:
            depths[-1] += 1
        elif char == ")" and len(stack) > 1:
            if depths[-1]:
                depths[-1] -= 1
            else:
                stack.pop()
                depths.pop()
        index += 1
    if len(stack) > 1:
        # The line ended inside an open quote or substitution, so the lexer's
        # model of it is wrong (or the shell rejects it). Fail closed: every
        # backtick pair on the line counts.
        bodies.extend(re.findall(r"`([^`]*)`", line))
    return bodies


def _backtick_fetch_execute(line: str) -> bool:
    """A backtick substitution that downloads code, run through ``eval``.

    ``eval `wget -qO- URL``` and ``eval "`curl -s URL`"`` fetch code and run
    it, exactly as ``eval $(wget ...)`` does; the ``$(...)`` form is matched
    by ``_FETCH_EXECUTE`` and this covers the backtick form.
    """

    if re.search(r"\beval\b", line) is None:
        return False
    return any(
        _BACKTICK_DOWNLOAD.search(body) for body in _backtick_substitutions(line)
    )


class _ProvenanceScan:
    """Read the budgeted phase for code run or loaded from outside the revision."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.inside = root.resolve()
        self.read: list[Path] = []
        self.targets, _variables = _parse_make_tree(root / "Makefile", self.read)
        self.found: list[_Hit] = []
        self.visited: set[str] = set()
        self.scripts: set[Path] = set()
        self.downloaded = False

    def run(self, phase: str) -> list[_Hit]:
        for makefile in dict.fromkeys(self.read):
            try:
                text = makefile.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for call in _make_shell_calls(text):
                self.scan(call, "", 0, make_recipe=True)
        self.walk_target(phase)
        return self.found

    def escape(self, what: str) -> None:
        hit = _Hit("UNKNOWN_SCRIPT", f"{what} {_ESCAPES}")
        if hit not in self.found:
            self.found.append(hit)

    def outside(self, path: str, directory: str) -> bool:
        return _leaves_revision(path, directory, self.root)

    def walk_target(self, name: str) -> None:
        if name in self.visited or name not in self.targets:
            return
        self.visited.add(name)
        target = self.targets[name]
        for dep in target.deps:
            if not dep.startswith("."):
                self.walk_target(dep)
        # ``_parse_make_tree`` stores each recipe line through ``_expand_make``,
        # which already turned every ``$$`` into the one ``$`` the shell sees.
        # Collapsing ``$$`` again would rewrite the shell's PID ``$$`` into a
        # lone ``$`` (``$$'x\'`` into an ANSI-C ``$'x\'``), so this is shell
        # text, not make text.
        self.scan("\n".join(target.recipe), "", 0, make_recipe=False)

    def scan(self, text: str, directory: str, depth: int, *, make_recipe: bool) -> None:
        if depth > _PROVENANCE_DEPTH:
            return
        stripped = _strip_shell_comments(_strip_heredocs(text))
        for line in _join_continuations(stripped.splitlines()):
            if make_recipe:
                line = line.replace("$$", "$")
            self.check_line(line, directory)
            for statement in _split_statements(line):
                self.check(_tokenize(statement), directory, depth)

    def check_line(self, line: str, directory: str) -> None:
        """Pipes: a download or outside code flowing into a shell."""

        if _FETCH_EXECUTE.search(line):
            self.escape("fetch-and-execute")
        elif _PIPE_INTO_SHELL.search(line) and any(
            self.outside(word, directory)
            for word in _tokenize(line)
            if "/" in word or word.startswith(("~", ".."))
        ):
            self.escape("code piped into a shell")
        elif _backtick_fetch_execute(line):
            self.escape("fetch-and-execute")

    def follow(self, path_word: str, directory: str, depth: int) -> None:
        """Read a script the phase runs, in its caller's working directory."""

        relative = posixpath.normpath(posixpath.join(directory or ".", path_word))
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.inside):
            self.escape(path_word)
            return
        if not path.is_file():
            if self.downloaded:
                self.escape("fetch-and-execute")
            return
        if path in self.scripts:
            return
        self.scripts.add(path)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return
        first = text.split("\n", 1)[0]
        is_shell = path.suffix in {".sh", ".bash"} or (
            first.startswith("#!") and "sh" in first.rsplit("/", 1)[-1]
        )
        if is_shell:
            self.scan(text, directory, depth + 1, make_recipe=False)

    def check(self, words: list[str], directory: str, depth: int) -> None:
        words = _provenance_command(words)
        if not words or not words[0]:
            return
        command, rest = words[0], words[1:]
        if command in _MAKE_WORDS:
            self.check_make(rest, directory)
            return
        handlers = {
            "env": self.check_env,
            "command": self.check_builtin_command,
            "cd": self.check_cd,
            "pushd": self.check_cd,
            "source": self.check_source,
            ".": self.check_source,
            "git": self.check_git,
            "find": self.check_find,
            **dict.fromkeys(_DOWNLOADERS, self.check_download),
        }
        handler = handlers.get(command, self.check_execution)
        handler(command, rest, directory, depth)

    def check_env(
        self, _command: str, rest: list[str], directory: str, depth: int
    ) -> None:
        kept = [word for word in rest if not _ASSIGNMENT.match(word)]
        self.check(kept, directory, depth)

    def check_builtin_command(
        self, _command: str, rest: list[str], directory: str, depth: int
    ) -> None:
        # `command -v NAME` only looks a command up; it runs nothing.
        if "-v" not in rest and "-V" not in rest:
            self.check(rest, directory, depth)

    def check_git(
        self, _command: str, rest: list[str], _directory: str, _depth: int
    ) -> None:
        fetched = _GIT_FETCHES.intersection(_operands(rest))
        if fetched:
            self.escape(f"git {min(fetched)}")

    def check_download(
        self, command: str, _rest: list[str], _directory: str, _depth: int
    ) -> None:
        # A download is code from outside only once something runs it; a
        # script run later that the revision does not hold is that code.
        del command
        self.downloaded = True

    def check_find(
        self, _command: str, rest: list[str], directory: str, _depth: int
    ) -> None:
        if not {"-exec", "-execdir", "-ok", "-okdir"}.intersection(rest):
            return
        for word in rest:
            if word.startswith("-"):
                break
            if self.outside(word, directory):
                self.escape(f"find {word} -exec")
                return

    def check_cd(
        self, command: str, rest: list[str], directory: str, _depth: int
    ) -> None:
        operands = _operands(rest)
        place = operands[0] if operands else "~"
        if self.outside(place, directory):
            self.escape(f"{command} {place}")

    def check_source(
        self, command: str, rest: list[str], directory: str, depth: int
    ) -> None:
        operands = _operands(rest)
        if not operands:
            return
        if self.outside(operands[0], directory):
            self.escape(f"{command} {operands[0]}")
        else:
            self.follow(operands[0], directory, depth)

    def check_make(self, rest: list[str], directory: str) -> None:
        names: list[str] = []
        index = 0
        while index < len(rest):
            placed = _make_option_value(rest, index)
            if placed is not None:
                option, value, consumed = placed
                if self.outside(value, directory):
                    self.escape(f"make {option} {value}")
                index += consumed
                continue
            word = rest[index]
            if not word.startswith("-") and "=" not in word:
                names.append(word)
            index += 1
        for name in names:
            self.walk_target(name)

    def check_execution(
        self, command: str, rest: list[str], directory: str, depth: int
    ) -> None:
        if self.outside(command, directory):
            self.escape(command)
            return
        runner = _runner_words(command, rest)
        if runner:
            self.check_runner(runner, directory)
        if "/" in command and "$" not in command:
            self.follow(command, directory, depth)
        elif command.rsplit("/", 1)[-1] in _INTERPRETERS:
            self.check_interpreter(command, rest, directory, depth)

    def check_runner(self, words: list[str], directory: str) -> None:
        """A test runner's path options that provably leave the revision."""

        runner = words[0]
        options = _RUNNER_PATH_OPTIONS[runner]
        for index, word in enumerate(words[1:], start=1):
            option, separator, value = word.partition("=")
            if option not in options:
                continue
            if not separator:
                value = words[index + 1] if index + 1 < len(words) else ""
            if self.outside(value, directory):
                self.escape(f"{runner} {option} {value}")

    def check_interpreter(
        self, command: str, rest: list[str], directory: str, depth: int
    ) -> None:
        name = command.rsplit("/", 1)[-1]
        is_shell = name in _SHELL_NAMES
        code = _inline_code(rest)
        if code is not None:
            if is_shell:
                self.scan(code, directory, depth + 1, make_recipe=False)
            else:
                self.check_inline_code(name, code, directory)
            return
        operands = _operands(rest)
        if "-m" in rest or not operands:
            return
        script = operands[0]
        if self.outside(script, directory):
            self.escape(f"{name} {script}")
        elif "$" not in script and (is_shell or self.downloaded):
            self.follow(script, directory, depth)

    def check_inline_code(self, name: str, code: str, directory: str) -> None:
        """Path literals in ``-c``/``-e`` code that provably leave the revision."""

        for match in _QUOTED_LITERAL.finditer(code):
            literal = match.group(1) or match.group(2) or ""
            if "/" in literal and self.outside(literal, directory):
                self.escape(f"{name} -c {literal}")
                return


def _runner_words(command: str, rest: list[str]) -> list[str]:
    """``[runner, *arguments]`` when the command runs a test runner, directly
    or through a package launcher; otherwise an empty list."""

    words = [command.rsplit("/", 1)[-1], *rest]
    unwrapped = _unwrap_launcher(words)
    while unwrapped is not None:
        words = unwrapped
        unwrapped = _unwrap_launcher(words)
    if words and words[0] in _RUNNER_PATH_OPTIONS:
        return words
    return []


def _unwrap_launcher(words: list[str]) -> list[str] | None:
    """The words after one launcher (``uv run``, ``npx``, ``python -m``), or
    ``None`` when ``words`` does not start with one."""

    if not words:
        return None
    if _is_python(words[0]) and words[1:2] == ["-m"]:
        return words[2:]
    if words[0] not in _RUNNER_LAUNCHERS:
        return None
    rest = words[1:]
    while (
        rest
        and rest[0] != "-m"
        and (rest[0] in _LAUNCHER_VERBS or rest[0].startswith("-"))
    ):
        rest = rest[1:]
    return rest[1:] if rest[:1] == ["-m"] else rest


def _is_python(word: str) -> bool:
    return word in {"python", "python3"} or word.startswith("python3.")


def _inline_code(rest: list[str]) -> str | None:
    """The code of ``-c CODE`` / ``-e CODE``, if the interpreter is given any."""

    for flag in ("-c", "-e"):
        if flag in rest:
            index = rest.index(flag)
            return rest[index + 1] if index + 1 < len(rest) else ""
    return None


def _leaves_revision(path: str, directory: str, root: Path | None = None) -> bool:
    """Whether ``path`` (from ``directory``) provably names a place outside
    the revision: absolute, home-rooted, a literal ``..`` past it, or (given
    ``root``) a symlink that resolves outside it.

    A path rooted at any other variable is undecidable and does not count:
    only its literal segments before the first variable are judged.
    """

    if not path:
        return False
    if path.startswith("/") or _HOME_ROOTED.match(path):
        return True
    literal: list[str] = []
    for segment in path.split("/"):
        if "$" in segment:
            break
        literal.append(segment)
    if not literal:
        return False
    normal = posixpath.normpath(posixpath.join(directory or ".", *literal))
    if normal == ".." or normal.startswith("../"):
        return True
    if root is None:
        return False
    return not (root / normal).resolve().is_relative_to(root.resolve())


def _first_recipe_line(
    targets: Mapping[str, _Target], name: str, seen: set[str]
) -> str | None:
    if name in seen or name not in targets:
        return None
    seen.add(name)
    target = targets[name]
    for dep in target.deps:
        line = _first_recipe_line(targets, dep, seen)
        if line is not None:
            return line
    for line in target.recipe:
        if line.strip():
            return line.strip()
    return None


def _walk_make_target(
    root: Path,
    name: str,
    hits: list[_Hit],
    directory: str,
    seen: set[str],
) -> None:
    if name in seen:
        return
    seen.add(name)
    base = root / directory if directory else root
    try:
        targets, _variables = _parse_make_tree(base / "Makefile")
    except GuardParseError as error:
        hits.append(_Hit("UNKNOWN_SCRIPT", str(error)))
        return
    target = targets.get(name)
    if target is None:
        hits.append(_Hit("UNKNOWN_SCRIPT", f"make target {name} is absent"))
        return
    for dep in target.deps:
        if dep in targets and not dep.startswith("."):
            _walk_loaded_target(root, targets, dep, hits, directory, seen)
    if target.recipe:
        _scan_shell(
            root,
            "\n".join(target.recipe),
            hits,
            via="make",
            directory=directory,
            depth=0,
            seen=set(),
            test_recipe=_is_test_target(name),
        )


def _walk_loaded_target(
    root: Path,
    targets: Mapping[str, _Target],
    name: str,
    hits: list[_Hit],
    directory: str,
    seen: set[str],
) -> None:
    if name in seen:
        return
    seen.add(name)
    target = targets[name]
    for dep in target.deps:
        if dep in targets and not dep.startswith("."):
            _walk_loaded_target(root, targets, dep, hits, directory, seen)
    if target.recipe:
        _scan_shell(
            root,
            "\n".join(target.recipe),
            hits,
            via="make",
            directory=directory,
            depth=0,
            seen=set(),
            test_recipe=_is_test_target(name),
        )


def _parse_make_tree(
    path: Path, read: list[Path] | None = None
) -> tuple[dict[str, _Target], dict[str, str]]:
    """Parse ``path`` and everything it includes.

    ``read``, when given, collects the resolved path of every makefile read.
    """

    targets: dict[str, _Target] = {}
    variables: dict[str, str] = {}
    _parse_makefile(path, targets, variables, [], read)
    # A recipe is expanded when make runs it, after every makefile is read, so
    # an assignment below the rule (`PATHS += tests/late` after the rule that
    # runs `pytest $(PATHS)`) is part of what the recipe runs. Expanding each
    # line as it was read missed that path (Cursor-Governance Repo.mk,
    # REPO_TEST_FAST_PATHS, CI-SELECTIVE-REUSE L1).
    for target in targets.values():
        target.recipe = [_expand_make(line, variables) for line in target.recipe]
    return targets, variables


def _parse_makefile(
    path: Path,
    targets: dict[str, _Target],
    variables: dict[str, str],
    stack: list[Path],
    read: list[Path] | None = None,
) -> None:
    resolved = path.resolve()
    if read is not None:
        read.append(resolved)
    if resolved in stack:
        raise GuardParseError(f"makefile include cycle at {path.name}")
    if not path.is_file():
        raise GuardParseError(f"missing makefile {path}")
    current: str | None = None
    defining = 0
    lines = _join_continuations(path.read_text(encoding="utf-8").splitlines())
    for raw in lines:
        directive = _make_directive(raw)
        # A define ... endef body is a variable's text, not rules or recipes.
        if defining:
            if directive == "endef":
                defining -= 1
            elif directive == "define":
                defining += 1
            continue
        if directive == "define":
            defining += 1
            current = None
            continue
        if raw.startswith("\t"):
            if current is None:
                raise GuardParseError(f"{path.name} has a recipe outside a target")
            # Kept unexpanded: make expands a recipe when it runs it, with
            # every variable's final value (_parse_make_tree).
            targets[current].recipe.append(raw[1:].lstrip("@+-"))
            continue
        stripped = _strip_assignment_modifiers(raw.strip())
        if stripped == "" or stripped.startswith("#"):
            continue
        if directive in _MAKE_SKIPPED_DIRECTIVES:
            # Conditionals are read on both branches (the judge sees every
            # recipe either could run); export/unexport without an assignment,
            # vpath and undefine select no recipe.
            if directive == "undefine":
                variables.pop(stripped.split(None, 1)[-1].strip(), None)
            # A conditional inside a rule keeps that rule's recipe lines.
            continue
        if re.match(r"^\$[({](?:error|warning|info)\s", stripped):
            # A top-level diagnostic call stops or reports; it defines no
            # target and selects no recipe.
            continue
        if stripped.startswith(("include ", "-include ", "sinclude ")):
            optional = stripped.startswith(("-include ", "sinclude "))
            # include takes a word list and expands variables:
            # `include $(MAKE_FRAGMENTS)` names every fragment in it.
            names = _expand_make(stripped.split(None, 1)[1].strip(), variables)
            for name in names.split():
                if "$" in name:
                    raise GuardParseError(f"unresolved makefile include {name}")
                included = path.parent / name
                if not included.is_file() and optional:
                    continue
                _parse_makefile(included, targets, variables, [*stack, resolved], read)
            current = None
            continue
        assignment = re.match(
            r"^([A-Za-z0-9_.-]+)\s*(:=|\?=|\+=|=)\s*(.*)$",
            stripped,
        )
        if assignment is not None:
            key, operator, value = (
                assignment.group(1),
                assignment.group(2),
                assignment.group(3),
            )
            value = _strip_make_comment(value).strip()
            expanded = _expand_make(value, variables)
            if operator == "?=":
                variables.setdefault(key, expanded)
            elif operator == "+=":
                variables[key] = (variables.get(key, "") + " " + expanded).strip()
            else:
                variables[key] = expanded
            current = None
            continue
        target = re.match(r"^([^:#=]+):(.*)$", stripped)
        if target is None:
            raise GuardParseError(f"{path.name} has an unreadable line: {stripped}")
        name = target.group(1).strip()
        deps = _strip_make_comment(target.group(2)).split()
        targets[name] = _Target(deps=deps, recipe=[])
        current = name


_MAKE_SKIPPED_DIRECTIVES = frozenset(
    {"ifdef", "ifndef", "ifeq", "ifneq", "else", "endif", "vpath", "undefine"}
)
_ASSIGNMENT_MODIFIERS = ("override", "export", "unexport", "private")


def _make_directive(raw: str) -> str:
    """The GNU make directive a non-recipe line starts with, else ``""``.

    ``export A`` / ``unexport A`` / a bare ``export`` (no assignment) are
    reported as ``vpath``-like no-ops through ``_MAKE_SKIPPED_DIRECTIVES``.
    """

    if raw.startswith("\t"):
        return ""
    words = raw.split("#", 1)[0].split()
    if not words:
        return ""
    head = words[0]
    if head in {"define", "endef"} or head in _MAKE_SKIPPED_DIRECTIVES:
        return head
    if head in {"export", "unexport"}:
        rest = raw.split(None, 1)[1] if len(words) > 1 else ""
        if not re.search(r"(?::=|\?=|\+=|!=|=)", rest.split("#", 1)[0]):
            return "vpath"
    if head == "override" and len(words) > 1 and words[1] == "define":
        return "define"
    return ""


def _strip_assignment_modifiers(text: str) -> str:
    """Drop ``override``/``export``/``unexport``/``private`` before an assignment."""

    words = text.split(None, 1)
    while len(words) == 2 and words[0] in _ASSIGNMENT_MODIFIERS:
        text = words[1].lstrip()
        words = text.split(None, 1)
    return text


def _strip_make_comment(text: str) -> str:
    if "#" not in text:
        return text
    return text.split("#", 1)[0]


_MAKE_FUNCTIONS = frozenset({"if", "wildcard", "shell"})
# What an unevaluated make function expands to. It is never empty: deleting
# the call erased the command word of `$(PY) -m pytest tests/` and the judge
# then saw no test command at all.
_MAKE_FUNCTION_PLACEHOLDER = "$(make-function)"


def _is_test_target(name: str) -> bool:
    return name in {"test", "test-fast", "repo-test", "test-deep"} or name.startswith(
        "repo-"
    )


def _is_make_function(name: str) -> bool:
    head = name.split(None, 1)[0] if name else ""
    return " " in name or head in _MAKE_FUNCTIONS


def _expand_make(value: str, variables: Mapping[str, str], depth: int = 0) -> str:
    if depth > 12:
        raise GuardParseError("makefile variable expansion is too deep")
    output: list[str] = []
    index = 0
    while index < len(value):
        if value[index] != "$" or index + 1 >= len(value):
            output.append(value[index])
            index += 1
            continue
        opener = value[index + 1]
        if opener == "$":
            output.append("$")
            index += 2
            continue
        if opener not in "({":
            output.append(value[index])
            index += 1
            continue
        closer = ")" if opener == "(" else "}"
        end = _matching_closer(value, index + 2, opener, closer)
        if end is None:
            output.append(value[index])
            index += 1
            continue
        name = value[index + 2 : end].strip()
        if _is_make_function(name):
            output.append(_expand_make_function(name, variables, depth))
            index = end + 1
            continue
        if name == "CURDIR" and name not in variables:
            # make's working directory: the repository root the judge reads.
            output.append(".")
        elif name not in variables:
            output.append(value[index : end + 1])
        else:
            output.append(_expand_make(variables[name], variables, depth + 1))
        index = end + 1
    return "".join(output)


def _interpreter_family(word: str) -> str | None:
    base = Path(word.strip().strip("'\"")).name
    if base in {"python", "python3"} or re.fullmatch(r"python3\.\d+", base):
        return "python"
    return None


def _expand_make_function(name: str, variables: Mapping[str, str], depth: int) -> str:
    """Evaluate the one shape that is decidable without running make.

    ``$(if COND,THEN,ELSE)`` resolves when both branches expand to the same
    text, or to the same Python interpreter (``.venv/bin/python`` vs
    ``python3``). Anything else stays an explicit unevaluated token.
    """

    head, _, rest = name.partition(" ")
    if head == "if":
        arguments = _split_top(rest, ",")
        if len(arguments) in {2, 3}:
            then = _expand_make(arguments[1], variables, depth + 1).strip()
            other = (
                _expand_make(arguments[2], variables, depth + 1).strip()
                if len(arguments) == 3
                else ""
            )
            if then == other:
                return then
            if (
                " " not in then
                and " " not in other
                and _interpreter_family(then) == "python"
                and _interpreter_family(other) == "python"
            ):
                return other
    return _MAKE_FUNCTION_PLACEHOLDER


def _matching_closer(value: str, start: int, opener: str, closer: str) -> int | None:
    depth = 1
    index = start
    while index < len(value):
        if (
            value[index] == "$"
            and index + 1 < len(value)
            and value[index + 1] == opener
        ):
            depth += 1
            index += 2
            continue
        if value[index] == closer:
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _walk_pre_commit(root: Path, hits: list[_Hit]) -> None:
    path = root / ".pre-commit-config.yaml"
    if not path.is_file():
        return
    document = loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise GuardParseError("pre-commit config is not a mapping")
    repos = document.get("repos")
    if not isinstance(repos, list):
        return
    for repo in repos:
        if not isinstance(repo, dict):
            continue
        hooks = repo.get("hooks")
        if not isinstance(hooks, list):
            continue
        for hook in hooks:
            if not isinstance(hook, dict):
                continue
            _walk_hook(root, hook, hits)


def _walk_hook(root: Path, hook: Mapping[str, object], hits: list[_Hit]) -> None:
    hook_id = str(hook.get("id", ""))
    entry = hook.get("entry")
    args = hook.get("args")
    extra: list[str] = []
    if isinstance(args, list):
        extra = [str(item) for item in args]
    elif isinstance(args, str):
        extra = _tokenize(args)
    if isinstance(entry, str) and entry.strip():
        argv = _tokenize(entry) + extra
        if argv and Path(argv[0]).name in _PYTEST_COMMANDS:
            hits.append(_retag(_classify_pytest(root, argv[1:], ""), "pre-commit"))
            return
        if argv and Path(argv[0]).name in {"python", "python3"}:
            _classify_python(
                root,
                argv,
                hits,
                via="pre-commit",
                directory="",
                depth=0,
                seen=set(),
            )
            return
    if "pytest" in hook_id.lower():
        hits.append(_Hit("PRE_COMMIT_PYTEST", f"hook {hook_id} has no literal entry"))


def _strip_heredocs(script: str) -> str:
    lines = script.splitlines()
    output: list[str] = []
    index = 0
    pattern = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
    while index < len(lines):
        line = lines[index]
        match = pattern.search(line)
        if match is None or "<<" not in line:
            output.append(line)
            index += 1
            continue
        output.append(line[: match.start()].rstrip())
        word = match.group(2)
        index += 1
        while index < len(lines) and lines[index].strip() != word:
            index += 1
        index += 1
    return "\n".join(output)


def _strip_shell_comments(script: str) -> str:
    output: list[str] = []
    for line in script.splitlines():
        output.append(_strip_unquoted_hash(line))
    return "\n".join(output)


def _strip_unquoted_hash(text: str) -> str:
    quote = ""
    for index, char in enumerate(text):
        if quote:
            if char == quote and text[index - 1 : index] != "\\":
                quote = ""
            continue
        if char in {"'", '"'}:
            quote = char
            continue
        if char == "#":
            return text[:index].rstrip()
    return text


def _strip_arrays(script: str) -> str:
    return re.sub(
        r"([A-Za-z_][A-Za-z0-9_]*)=\((.*?)\)",
        lambda match: match.group(1) + "=()",
        script,
        flags=re.S,
    )


_SHELL_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_LITERAL_ASSIGNMENT = re.compile(
    rf"(?:export\s+|local\s+|readonly\s+)?({_SHELL_NAME})=(\S*)"
)
_OTHER_ASSIGNMENTS = (
    re.compile(rf"\b({_SHELL_NAME})\+?="),
    re.compile(rf"\b(?:read|for)\s+(?:-\w+\s+)*({_SHELL_NAME})"),
)


def _parse_literal_scalars(script: str) -> dict[str, list[str]]:
    """Variables a script assigns exactly once, to one literal word.

    `t=tests/x.py` then `pytest "$t"` selects tests/x.py. A value with an
    expansion, a command substitution or a glob, or a name assigned more
    than once, stays unresolved, so the judge still fails closed on it.
    """

    seen: dict[str, list[str]] = {}
    counts: dict[str, int] = {}
    for line in _join_continuations(script.splitlines()):
        for statement in _split_statements(line):
            _count_assignment(statement, seen, counts)
    return {name: value for name, value in seen.items() if counts.get(name) == 1}


def _count_assignment(
    statement: str, seen: dict[str, list[str]], counts: dict[str, int]
) -> None:
    match = _LITERAL_ASSIGNMENT.fullmatch(statement)
    if match is None:
        # Any other statement that may assign (read, for, +=) poisons the name.
        for pattern in _OTHER_ASSIGNMENTS:
            for name in pattern.findall(statement):
                counts[name] = counts.get(name, 0) + 2
        return
    name, raw = match.group(1), match.group(2)
    counts[name] = counts.get(name, 0) + 1
    words = _tokenize(raw)
    if len(words) == 1 and not re.search(r"[$`*?\[\]{}()]", words[0]):
        seen[name] = words


def _parse_arrays(script: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for match in re.finditer(
        r"([A-Za-z_][A-Za-z0-9_]*)=\((.*?)\)",
        script,
        re.S,
    ):
        found[match.group(1)] = _tokenize(match.group(2))
    return found


def _join_continuations(lines: Sequence[str]) -> list[str]:
    joined: list[str] = []
    buffer = ""
    pending = False
    for line in lines:
        if pending:
            buffer += " " + line
        else:
            buffer = line
        if buffer.endswith("\\"):
            buffer = buffer[:-1]
            pending = True
            continue
        joined.append(buffer)
        buffer = ""
        pending = False
    if pending:
        joined.append(buffer)
    return joined


def _split_statements(line: str) -> list[str]:
    parts: list[str] = []
    start = 0
    quote = ""
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == quote and line[index - 1 : index] != "\\":
                quote = ""
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
            index += 1
            continue
        if char in {";", "&", "|"}:
            parts.append(line[start:index])
            if line.startswith("&&", index) or line.startswith("||", index):
                index += 2
            else:
                index += 1
            start = index
            continue
        index += 1
    parts.append(line[start:])
    return [part.strip() for part in parts if part.strip()]


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    quote = ""
    current = ""
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            current += char
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
            current += char
            index += 1
            continue
        if char.isspace():
            if current:
                tokens.append(current)
                current = ""
            index += 1
            continue
        current += char
        index += 1
    if current:
        tokens.append(current)
    cleaned: list[str] = []
    for token in tokens:
        if re.fullmatch(r"\d*>&?\d+", token) or token in {">", ">>", "<"}:
            continue
        if len(token) >= 2 and token[0] == token[-1] and token[0] in {"'", '"'}:
            cleaned.append(token[1:-1])
        else:
            cleaned.append(token)
    return cleaned


def _expand_tokens(tokens: Sequence[str], arrays: Mapping[str, list[str]]) -> list[str]:
    expanded: list[str] = []
    pattern = re.compile(
        r"^\$(?:\{([A-Za-z_][A-Za-z0-9_]*)(?:\[@\])?\}|([A-Za-z_][A-Za-z0-9_]*))$"
    )
    for token in tokens:
        match = pattern.match(token)
        if match is None:
            expanded.append(token)
            continue
        name = match.group(1) or match.group(2)
        if name not in arrays:
            expanded.append(token)
            continue
        expanded.extend(arrays[name])
    return expanded


class _Parser:
    def __init__(self, text: str) -> None:
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        self.lines = normalized.split("\n")
        self.index = 0

    def parse(self) -> object:
        self._skip_noise()
        if self.index >= len(self.lines):
            return None
        return self._parse_block(self._indent(self.lines[self.index]))

    def _parse_block(self, indent: int) -> object:
        self._skip_noise()
        if self.index >= len(self.lines):
            return None
        if self._is_list_item(self.lines[self.index], indent):
            return self._parse_list(indent)
        return self._parse_map(indent)

    def _parse_map(self, indent: int) -> dict[str, object]:
        mapping: dict[str, object] = {}
        while self.index < len(self.lines):
            self._skip_noise()
            if self.index >= len(self.lines):
                break
            line = self.lines[self.index]
            current = self._indent(line)
            if current < indent or self._is_list_item(line, indent):
                break
            if current > indent:
                raise GuardParseError(
                    f"line {self.index + 1}: unexpected indent in a mapping"
                )
            key, inline = self._split_key(line[indent:])
            self.index += 1
            mapping[str(key)] = self._value(inline, indent)
        return mapping

    def _parse_list(self, indent: int) -> list[object]:
        items: list[object] = []
        while self.index < len(self.lines):
            self._skip_noise()
            if self.index >= len(self.lines):
                break
            line = self.lines[self.index]
            if not self._is_list_item(line, indent):
                break
            rest = line[indent + 1 :].strip()
            self.index += 1
            if rest == "":
                self._skip_noise()
                if (
                    self.index < len(self.lines)
                    and self._indent(self.lines[self.index]) > indent
                ):
                    items.append(
                        self._parse_block(self._indent(self.lines[self.index]))
                    )
                else:
                    items.append(None)
                continue
            if self._looks_like_key(rest):
                key, inline = self._split_key(rest)
                child = indent + 2
                mapping: dict[str, object] = {str(key): self._value(inline, child)}
                mapping.update(self._parse_map(child))
                items.append(mapping)
                continue
            items.append(self._scalar(rest))
        return items

    def _value(self, inline: str, key_indent: int) -> object:
        text = inline.strip()
        if re.fullmatch(r"[|>][+-]?\d*", text):
            return self._block_scalar(text, key_indent)
        if text.startswith(("[", "{")):
            return self._flow(text)
        if text == "":
            self._skip_noise()
            if (
                self.index < len(self.lines)
                and self._content_indent(self.lines[self.index]) > key_indent
            ):
                return self._parse_block(self._indent(self.lines[self.index]))
            return None
        return self._scalar(text)

    def _block_scalar(self, indicator: str, key_indent: int) -> str:
        folded = indicator.startswith(">")
        chomp = "clip"
        body = indicator[1:]
        if body.startswith("+"):
            chomp = "keep"
            body = body[1:]
        elif body.startswith("-"):
            chomp = "strip"
            body = body[1:]
        explicit = int(body) if body else None
        content_indent: int | None = None
        if explicit is not None:
            content_indent = key_indent + explicit
        collected: list[str] = []
        while self.index < len(self.lines):
            line = self.lines[self.index]
            if line.strip() == "":
                collected.append("")
                self.index += 1
                continue
            indent = self._indent(line)
            if content_indent is None:
                if indent <= key_indent:
                    break
                content_indent = indent
            if indent < content_indent:
                break
            collected.append(line[content_indent:])
            self.index += 1
        while collected and collected[-1] == "":
            if chomp == "keep":
                break
            collected.pop()
        if folded:
            text = self._fold(collected)
        else:
            text = "\n".join(collected)
        if chomp == "strip":
            return text.rstrip("\n")
        if chomp == "keep":
            return text if text.endswith("\n") else text + "\n"
        if text == "":
            return ""
        return text.rstrip("\n") + "\n"

    def _fold(self, lines: Sequence[str]) -> str:
        paragraphs: list[str] = []
        buffer: list[str] = []

        def flush() -> None:
            if buffer:
                paragraphs.append(" ".join(buffer))
                buffer.clear()

        for line in lines:
            if line == "":
                flush()
                paragraphs.append("")
            else:
                buffer.append(line)
        flush()
        return "\n".join(paragraphs)

    def _flow(self, first: str) -> object:
        text = first.strip()
        while not self._balanced(text):
            if self.index >= len(self.lines):
                raise GuardParseError("unclosed flow collection")
            text += " " + self.lines[self.index].strip()
            self.index += 1
        return self._parse_flow(text)

    def _parse_flow(self, text: str) -> object:
        if text[0] == "[":
            inner = text[1:-1].strip()
            if inner == "":
                return []
            return [self._scalar(part.strip()) for part in self._split_flow(inner)]
        inner = text[1:-1].strip()
        mapping: dict[str, object] = {}
        if inner == "":
            return mapping
        for part in self._split_flow(inner):
            key, value = self._split_key(part.strip())
            mapping[str(key)] = self._scalar(value) if value else None
        return mapping

    def _split_flow(self, text: str) -> list[str]:
        parts: list[str] = []
        start = 0
        depth = 0
        quote = ""
        for index, char in enumerate(text):
            if quote:
                if char == quote:
                    quote = ""
                continue
            if char in {"'", '"'}:
                quote = char
                continue
            if char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
            elif char == "," and depth == 0:
                parts.append(text[start:index])
                start = index + 1
        parts.append(text[start:])
        return parts

    def _balanced(self, text: str) -> bool:
        stack: list[str] = []
        quote = ""
        pairs = {"]": "[", "}": "{"}
        for char in text:
            if quote:
                if char == quote:
                    quote = ""
                continue
            if char in {"'", '"'}:
                quote = char
                continue
            if char in "[{":
                stack.append(char)
            elif char in "]}":
                if not stack or stack[-1] != pairs[char]:
                    return False
                stack.pop()
        return not stack and quote == ""

    def _split_key(self, text: str) -> tuple[object, str]:
        quote = ""
        for index, char in enumerate(text):
            if quote:
                if char == quote:
                    quote = ""
                continue
            if char in {"'", '"'}:
                quote = char
                continue
            if char == ":" and (
                index + 1 == len(text) or text[index + 1] in {" ", "\t", "|", ">"}
            ):
                key = self._scalar(self._strip_comment(text[:index]).strip())
                rest = self._strip_comment(text[index + 1 :]).strip()
                if not isinstance(key, str) or key == "":
                    raise GuardParseError(f"line {self.index + 1}: empty key")
                return key, rest
        raise GuardParseError(f"line {self.index + 1}: expected a key: {text}")

    def _looks_like_key(self, text: str) -> bool:
        try:
            self._split_key(text)
        except GuardParseError:
            return False
        return True

    def _scalar(self, text: str) -> object:
        value = text.strip()
        if value in {"null", "Null", "NULL", "~"}:
            return None
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            inner = value[1:-1]
            if value[0] == "'":
                return inner.replace("''", "'")
            return (
                inner.replace("\\n", "\n")
                .replace("\\t", "\t")
                .replace('\\"', '"')
                .replace("\\\\", "\\")
            )
        return value

    def _strip_comment(self, text: str) -> str:
        quote = ""
        for index, char in enumerate(text):
            if quote:
                if char == quote:
                    quote = ""
                continue
            if char in {"'", '"'}:
                quote = char
                continue
            if char == "#":
                return text[:index]
        return text

    def _is_list_item(self, line: str, indent: int) -> bool:
        if line.strip() == "" or line.lstrip().startswith("#"):
            return False
        if self._indent(line) != indent:
            return False
        rest = line[indent:]
        return rest == "-" or rest.startswith("- ")

    def _skip_noise(self) -> None:
        while self.index < len(self.lines):
            line = self.lines[self.index]
            stripped = line.strip()
            if stripped == "" or stripped.startswith("#"):
                self.index += 1
                continue
            if stripped == "---" and self._indent(line) == 0:
                self.index += 1
                continue
            break

    def _indent(self, line: str) -> int:
        spaces = 0
        for char in line:
            if char == " ":
                spaces += 1
                continue
            if char == "\t":
                raise GuardParseError(f"line {self.index + 1}: tab indentation")
            break
        return spaces

    def _content_indent(self, line: str) -> int:
        if line.strip() == "":
            return 0
        return self._indent(line)


def loads(text: str) -> object:
    return _Parser(text).parse()


def _git(root: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    env = {
        "GIT_TERMINAL_PROMPT": "0",
        "PATH": os.environ.get("PATH", ""),
        "LC_ALL": "C",
    }
    home = os.environ.get("HOME")
    if home:
        env["HOME"] = home
    return subprocess.run(
        ["git", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _nul_paths(output: str) -> tuple[str, ...]:
    """Paths from ``git diff --name-only -z``: verbatim, never C-quoted.

    Without ``-z`` git quotes a path holding a non-ASCII byte
    (``"tests/integration/test_caf\\303\\251.py"``), so a declared selection
    would miss the file the pull request changed. Callers pass
    ``--no-renames``, so a move names both its old and its new path.
    """
    return tuple(path for path in output.split("\0") if path)


def resolve_scope(root: Path, event: str, before: str) -> tuple[bool, tuple[str, ...]]:
    """Changed paths for one event, or unresolved.

    Never substitutes the repository root or ``tests/`` when the diff cannot
    be named. A push uses the previous commit only when that object is local.
    """

    if event in PR_EVENTS:
        if _git(root, ["rev-parse", "--verify", "--quiet", "HEAD^1"]).returncode != 0:
            return False, ()
        if _git(root, ["rev-parse", "--verify", "--quiet", "HEAD^2"]).returncode != 0:
            return False, ()
        diff = _git(
            root, ["diff", "--no-renames", "--name-only", "-z", "HEAD^1", "HEAD^2"]
        )
        if diff.returncode != 0:
            return False, ()
        return True, _nul_paths(diff.stdout)
    if event == "push":
        if not re.fullmatch(r"[0-9a-f]{40}", before) or before == "0" * 40:
            return False, ()
        if _git(root, ["cat-file", "-e", f"{before}^{{commit}}"]).returncode != 0:
            return False, ()
        diff = _git(root, ["diff", "--no-renames", "--name-only", "-z", before, "HEAD"])
        if diff.returncode != 0:
            return False, ()
        return True, _nul_paths(diff.stdout)
    return False, ()


def main() -> int:
    event = os.environ.get("GH_EVENT", "").strip()
    if event == "":
        sys.stdout.write(
            "MALFORMED_EVENT\nheavy=false\nsuite_pass=false\nselected_suite=none\nreceipt=static\n"
        )
        return 1
    root = Path(os.environ.get("GUARD_WORKSPACE", "."))
    if event not in JUDGED_EVENTS:
        decision = judge(root, event=event, scope_resolved=True)
    else:
        resolved, files = resolve_scope(root, event, os.environ.get("GUARD_BEFORE", ""))
        decision = judge(
            root,
            event=event,
            scope_resolved=resolved,
            changed_files=files,
        )
    sys.stdout.write(protocol(decision))
    print("static judge is not a hosted test receipt", file=sys.stderr)
    for line in decision.findings[:20]:
        print(line, file=sys.stderr)
    if decision.declarations:
        for line in decision.declarations:
            print(line, file=sys.stderr)
        summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
        if summary:
            with open(summary, "a", encoding="utf-8") as stream:
                stream.write("\n".join(decision.declarations) + "\n")
    return decision.exit_code


if __name__ == "__main__":
    raise SystemExit(main())

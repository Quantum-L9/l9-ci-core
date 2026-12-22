#!/usr/bin/env python3
"""Diff-derived pull-request class for Core's org CI (CI-CLASS, AGENTS.md §59).

Every org-ci job runs this module, fetched from the workflow's own revision
(``github.workflow_sha``), as its class step. It reads one thing a pull request
cannot change, Core's ``.l9/pr-classes.json`` at that same revision, and one
thing it can, the base..head diff. It decides:

* ``class``: ``docs``, ``tests``, ``ci``, ``pin`` or ``code``. A mixed diff takes
  the strictest class it touches: code > ci > pin > tests > docs.
* ``lean``: ``true`` only when the class is ``docs`` and Core has the
  repository ``on``. A lean job runs its class step and reports
  ``not applicable``. Every other value runs the job's full body.
* ``codeql``: ``short`` only when Core has the repository ``on`` and the diff
  touches no file of a language CodeQL analyses. Every other value is ``full``.

It fails closed upward, never to a failure: an unreadable base, an unknown
event, an empty diff, a missing or malformed configuration, or any error is
class ``code``, ``lean=false``, ``codeql=full``, and the exit status is 0. The
job then runs its full body, as it did before this module existed.

    PR_CLASS_JOB=<job> REPOSITORY=<owner/name> EVENT_NAME=<event> \\
    REVISION=<github.sha> PR_CLASS_OUTPUT=<file> python3 -I tools/pr_class.py

Every input is the environment (``main``); ``GITHUB_SHA`` and
``GITHUB_EVENT_PATH`` are the runner's own. ``PR_CLASS_OUTPUT`` receives
``key=value`` lines for ``$GITHUB_OUTPUT``; stdout carries the human line and
the job-summary line.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

SCHEMA = "l9.pr-classes/v1"
#: Core's switch, beside this module's tools/ directory at the same revision.
CONFIG = Path(__file__).resolve().parent.parent / ".l9" / "pr-classes.json"
CLASSES = ("docs", "tests", "pin", "ci", "code")  # weakest to strictest
RANK = {name: index for index, name in enumerate(CLASSES)}
MODES = ("off", "shadow", "on")
CLASSED_EVENTS = frozenset({"pull_request", "merge_group"})
RAISING_LABEL = "ci:full"
REGULAR_FILE = "100644"
ABSENT = "000000"
SHA = re.compile(r"^[0-9a-f]{40}$")

CONFIG_KEYS = frozenset({"schema", "kill_switch", "repositories"})
REPOSITORY_KEYS = frozenset(
    {
        "mode",
        "docs_allowlist",
        "code_docs",
        "test_roots",
        "test_phase",
        "test_exclusions",
        "test_runner",
        "audit_intensity",
    }
)
#: The runner whose session lines measure a repository's suite; ``pytest``
#: when undeclared. The others are file-grained (tools/expected_tests.py
#: FILE_RUNNERS), and their ``test_roots`` name the runner's test files.
TEST_RUNNERS = ("pytest", "node-test", "vitest")
#: CI-RECEIPT-INTEGRITY: a test the repository deliberately leaves out of its
#: suite is declared, with the reason, so the Analyze receipt can tell a
#: declared exclusion from an undeclared shortfall (tools/analyze_receipt.py).
TEST_EXCLUSION_KEYS = frozenset({"paths", "why"})
#: A make phase name (a facade target), as run-repository-verification names
#: its per-phase session files.
PHASE_NAME = re.compile(r"[a-z][a-z0-9-]*")
#: Audit intensity tiers, weakest to strictest (C1, conformance-auditor-2026-12-08).
#: Advisory: no workflow consumes them yet. ``routine``: deterministic CI only;
#: ``standard``: CI + targeted structural checks; ``high_impact``: CI + a
#: specialist LLM audit; ``critical``: an independent adversarial audit +
#: executable probes.
TIERS = ("routine", "standard", "high_impact", "critical")
TIER_RANK = {name: index for index, name in enumerate(TIERS)}
AUDIT_INTENSITY_KEYS = frozenset({"default", "rules"})
AUDIT_RULE_KEYS = frozenset({"tier", "paths", "why"})
#: A repository that declares no ``audit_intensity`` is ``standard``: CI plus
#: targeted structural checks, which is what every pull request already gets.
UNDECLARED_TIER = "standard"

# Paths that are never docs, whatever a repository declares (spec section 2.4).
CI_GLOBS = (
    ".github/**",
    "**/action.yml",
    "**/action.yaml",
    ".l9/**",
    "**/Makefile",
    "**/GNUmakefile",
    "**/makefile",
    "**/Repo.mk",
    "**/*.mk",
)
PIN_PATTERN = re.compile(
    r"(^|/)(pyproject\.toml|uv\.lock|setup\.py|setup\.cfg|requirements[^/]*\.txt"
    r"|constraints[^/]*\.txt|Pipfile(\.lock)?|poetry\.lock|pdm\.lock|package\.json"
    r"|package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml"
    r"|bun\.lockb?|Cargo\.(toml|lock)|Gemfile(\.lock)?|go\.(mod|sum))$"
)
CORE_CODE_GLOBS = ("generated/**", "tools/pr_class.py")
# DOC-CLASS (cg-drain-12-16): an allowlisted path is docs only when it is a
# document a person reads: prose or an image. Data, source, archives and
# patches under a docs directory are read by formatters, tools and tests
# (Biome formatted docs/**/*.json in Cursor-Governance run 48206228780), so
# they are code. The suffix never grants docs: the allowlist still must match.
DOC_FILE = re.compile(r"\.(?:md|markdown|rst|txt|adoc|png|jpe?g|gif|webp)$", re.I)
# Files whose text names the paths they run; a docs path one of them names is code.
REFERENCE_GLOBS = (
    ".github/workflows/*.yml",
    ".github/workflows/*.yaml",
    "**/action.yml",
    "**/action.yaml",
    "**/Makefile",
    "**/GNUmakefile",
    "**/makefile",
    "**/Repo.mk",
    "**/*.mk",
)

# CodeQL (org-ci.yml `Resolve CodeQL's languages and base`). A changed path that
# matches any of these runs CodeQL in full. Each is that step's detection regex
# widened to the files the language's extractor also reads, so a doubt always
# lands on the full side.
CODEQL_TOUCH = (
    ("actions", re.compile(r"(?<![^/])\.github/", re.IGNORECASE)),
    ("actions", re.compile(r"(?<![^/])action\.ya?ml$", re.IGNORECASE)),
    ("python", re.compile(r"\.py[iw]?$", re.IGNORECASE)),
    (
        "javascript",
        re.compile(
            r"\.(js|jsx|mjs|cjs|ts|tsx|mts|cts|vue|svelte|html?|hbs|ejs|njk)$",
            re.IGNORECASE,
        ),
    ),
    (
        "ruby",
        re.compile(
            r"(?:\.(?:rb|erb|rake|gemspec)|(?:^|/)(?:Gemfile|Rakefile)(?:\.lock)?)$",
            re.IGNORECASE,
        ),
    ),
    ("java", re.compile(r"\.(java|kt|kts)$", re.IGNORECASE)),
    ("csharp", re.compile(r"\.(cs|cshtml|razor|csproj|sln)$", re.IGNORECASE)),
    ("rust", re.compile(r"(?:\.rs|(?:^|/)Cargo\.(?:toml|lock))$", re.IGNORECASE)),
)
# Configuration a language's extractor or security-extended queries read. Each
# counts only where the repository tracks that language's source, so a doubt
# runs CodeQL in full without making every data file full elsewhere. Java's
# Spring Boot actuator and Android manifest queries read .properties, .yml and
# .xml; C#'s web queries read Web.config / app.config; the JavaScript extractor
# reads JSON, YAML and XML. Which of these build-mode-none indexes is UNKNOWN,
# so each counts.
CODEQL_DATA = (
    (
        "javascript",
        re.compile(r"\.(js|jsx|mjs|cjs|ts|tsx|mts|cts)$", re.IGNORECASE),
        re.compile(r"\.(json|ya?ml|xml|raml)$", re.IGNORECASE),
    ),
    (
        "java",
        re.compile(r"\.(java|kt|kts)$", re.IGNORECASE),
        re.compile(r"\.(properties|xml|ya?ml|gradle|kts)$", re.IGNORECASE),
    ),
    (
        "csharp",
        re.compile(r"\.(cs|cshtml|razor)$", re.IGNORECASE),
        re.compile(r"\.(config|xml|json|resx|csproj|props|targets)$", re.IGNORECASE),
    ),
)


class ClassError(Exception):
    """A condition that forces class ``code``; the message is the reason."""


@dataclasses.dataclass(frozen=True)
class Entry:
    path: str
    src_mode: str
    dst_mode: str


@dataclasses.dataclass(frozen=True)
class Policy:
    mode: str
    docs_allowlist: tuple[str, ...] = ()
    code_docs: tuple[str, ...] = ()
    test_roots: tuple[str, ...] = ()


@dataclasses.dataclass
class Result:
    pr_class: str = "code"
    reason: str = ""
    mode: str = "off"
    lean: bool = False
    codeql: str = "full"
    codeql_reason: str = ""
    decisive: str = ""
    count: int = 0
    digest: str = ""
    notes: list[str] = dataclasses.field(default_factory=list)
    #: In shadow only: what ``on`` would have decided. Logged, never acted on.
    would_lean: bool = False
    would_codeql: str = ""
    #: ``rules_digest`` of the rules that classed this change, or "" when no
    #: policy was resolved. The shadow counter measures only runs under the
    #: rules now in force (DOC-CLASS, shadow_mismatch ``retire``).
    rules: str = ""

    def outputs(self) -> dict[str, str]:
        return {
            "class": self.pr_class,
            "reason": _line(self.reason),
            "mode": self.mode,
            "lean": "true" if self.lean else "false",
            "codeql": self.codeql,
            "codeql-reason": _line(self.codeql_reason),
            "decisive-path": _line(self.decisive),
            "path-count": str(self.count),
            "path-digest": self.digest,
            "rules": self.rules,
        }


def _line(text: str) -> str:
    return " ".join(str(text).split())[:500]


# --- globs -------------------------------------------------------------------


def glob_regex(pattern: str) -> re.Pattern[str]:
    """Translate a repository glob: ``**`` spans directories, ``*`` and ``?`` do not."""

    if not pattern or pattern.startswith("/") or "\\" in pattern:
        raise ClassError(f"glob {pattern!r} is not a relative repository glob")
    out = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    return re.compile("^" + "".join(out) + "$")


def _matches(path: str, globs: Iterable[str]) -> bool:
    return any(glob_regex(glob).match(path) for glob in globs)


# --- configuration -----------------------------------------------------------


def _globs(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item for item in value
    ):
        raise ClassError(f"{name} must be a list of non-empty globs")
    for glob in value:
        glob_regex(glob)
    return tuple(value)


def load_config(path: Path) -> dict[str, object]:
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ClassError(
            f"Core class configuration unreadable ({error.__class__.__name__})"
        ) from None
    if not isinstance(config, dict) or config.get("schema") != SCHEMA:
        raise ClassError(f"Core class configuration is not {SCHEMA}")
    unknown = sorted(set(config) - CONFIG_KEYS)
    if unknown:
        raise ClassError(f"Core class configuration has unknown keys {unknown}")
    if not isinstance(config.get("kill_switch"), bool):
        raise ClassError("Core class configuration kill_switch must be a boolean")
    repositories = config.get("repositories")
    if not isinstance(repositories, dict):
        raise ClassError("Core class configuration repositories must be an object")
    for name, entry in repositories.items():
        _policy(name, entry)
    return config


def _test_declarations(name: str, entry: dict[str, object]) -> None:
    """Validate the keys that say how a repository's suite is measured
    (``test_phase``, ``test_exclusions``, ``test_runner``); each needs
    ``test_roots``."""

    declared = [
        key for key in ("test_phase", "test_exclusions", "test_runner") if key in entry
    ]
    for key in declared:
        if "test_roots" not in entry:
            raise ClassError(f"{name}.{key} needs test_roots to measure")
    if "test_phase" in entry:
        phase = entry["test_phase"]
        if not isinstance(phase, str) or not PHASE_NAME.fullmatch(phase):
            raise ClassError(f"{name}.test_phase must be a make phase name")
    if "test_exclusions" in entry:
        parse_test_exclusions(name, entry["test_exclusions"])
    if "test_runner" in entry and entry["test_runner"] not in TEST_RUNNERS:
        raise ClassError(f"{name}.test_runner must be one of {list(TEST_RUNNERS)}")


def _policy(name: str, entry: object) -> Policy:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", name):
        raise ClassError(f"repository key {name!r} is not owner/name")
    if not isinstance(entry, dict):
        raise ClassError(f"{name}: entry must be an object")
    unknown = sorted(set(entry) - REPOSITORY_KEYS)
    if unknown:
        raise ClassError(f"{name}: unknown keys {unknown}")
    mode = entry.get("mode")
    if mode not in MODES:
        raise ClassError(f"{name}: mode must be one of {list(MODES)}")
    if "audit_intensity" in entry:
        _audit_policy(name, entry["audit_intensity"])
    _test_declarations(name, entry)
    return Policy(
        mode=str(mode),
        docs_allowlist=_globs(
            entry.get("docs_allowlist", []), f"{name}.docs_allowlist"
        ),
        code_docs=_globs(entry.get("code_docs", []), f"{name}.code_docs"),
        test_roots=_globs(entry.get("test_roots", []), f"{name}.test_roots"),
    )


def rules_digest(policy: Policy) -> str:
    """sha256 of the rules a class is decided by: this module and the policy.

    The classifier's own source and the repository's class-relevant policy
    (``docs_allowlist``, ``code_docs``, ``test_roots``). ``mode`` is left out:
    it decides what a class does, not which class a diff is. The shadow
    counter compares this against the rules now in force, so the exit clock
    restarts whenever either changes (DOC-CLASS, spec section 8).
    """

    policy_text = json.dumps(
        {
            "code_docs": list(policy.code_docs),
            "docs_allowlist": list(policy.docs_allowlist),
            "test_roots": list(policy.test_roots),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(Path(__file__).read_bytes())
    digest.update(b"\0")
    digest.update(policy_text.encode("utf-8"))
    return digest.hexdigest()


def resolve_policy(config: dict[str, object], repository: str) -> tuple[Policy, str]:
    """The repository's policy and why. The kill switch turns every repository off."""

    if config["kill_switch"]:
        return Policy(mode="off"), "kill switch: Core forces every repository to full"
    repositories = config["repositories"]
    assert isinstance(repositories, dict)
    lowered = {key.lower(): key for key in repositories}
    key = lowered.get(repository.lower())
    if key is None:
        return Policy(mode="off"), "repository not opted in"
    policy = _policy(key, repositories[key])
    if policy.mode == "off":
        return policy, "repository off"
    return policy, f"repository {policy.mode}"


# --- audit intensity (advisory) ----------------------------------------------


@dataclasses.dataclass(frozen=True)
class AuditRule:
    tier: str
    paths: tuple[str, ...]
    why: str


@dataclasses.dataclass(frozen=True)
class AuditPolicy:
    default: str
    rules: tuple[AuditRule, ...]


@dataclasses.dataclass(frozen=True)
class Intensity:
    """A pull request's audit intensity and the rule that decided it."""

    tier: str
    rule: str
    path: str = ""
    reason: str = ""


def _tier(value: object, name: str) -> str:
    if value not in TIERS:
        raise ClassError(f"{name} must be one of {list(TIERS)}")
    return str(value)


def parse_test_exclusions(
    name: str, value: object
) -> tuple[tuple[tuple[str, ...], str], ...]:
    """Validate a repository's ``test_exclusions``: each ``{"paths": [globs],
    "why": reason}``, the tests under ``paths`` deliberately left out of the
    suite and why. Returns ``((paths, why), ...)`` in declaration order."""

    if not isinstance(value, list) or not value:
        raise ClassError(f"{name}.test_exclusions must be a non-empty list")
    parsed = []
    for index, exclusion in enumerate(value):
        label = f"{name}.test_exclusions[{index}]"
        if not isinstance(exclusion, dict) or set(exclusion) != TEST_EXCLUSION_KEYS:
            raise ClassError(
                f"{label} must have exactly the keys {sorted(TEST_EXCLUSION_KEYS)}"
            )
        paths = _globs(exclusion["paths"], f"{label}.paths")
        if not paths:
            raise ClassError(f"{label}.paths must name at least one glob")
        why = exclusion["why"]
        if not isinstance(why, str) or not why.strip():
            raise ClassError(f"{label}.why must be a non-empty string")
        parsed.append((paths, why.strip()))
    return tuple(parsed)


def _audit_policy(name: str, value: object) -> AuditPolicy:
    """Validate a repository's ``audit_intensity`` object."""

    if not isinstance(value, dict):
        raise ClassError(f"{name}.audit_intensity must be an object")
    unknown = sorted(set(value) - AUDIT_INTENSITY_KEYS)
    if unknown:
        raise ClassError(f"{name}.audit_intensity: unknown keys {unknown}")
    default = _tier(
        value.get("default", UNDECLARED_TIER), f"{name}.audit_intensity.default"
    )
    if default == "routine":
        raise ClassError(f"{name}.audit_intensity.default may not be routine")
    rules = value.get("rules", [])
    if not isinstance(rules, list):
        raise ClassError(f"{name}.audit_intensity.rules must be a list")
    parsed = []
    for index, rule in enumerate(rules):
        label = f"{name}.audit_intensity.rules[{index}]"
        if not isinstance(rule, dict) or set(rule) != AUDIT_RULE_KEYS:
            raise ClassError(
                f"{label} must have exactly the keys {sorted(AUDIT_RULE_KEYS)}"
            )
        if not rule["paths"]:
            raise ClassError(f"{label}.paths must name at least one glob")
        why = rule["why"]
        if not isinstance(why, str) or not why.strip():
            raise ClassError(f"{label}.why must be a non-empty string")
        parsed.append(
            AuditRule(
                tier=_tier(rule["tier"], f"{label}.tier"),
                paths=_globs(rule["paths"], f"{label}.paths"),
                why=why,
            )
        )
    return AuditPolicy(default=default, rules=tuple(parsed))


def _path_tier(path: str, policy: Policy, audit: AuditPolicy) -> tuple[str, str]:
    """One changed path's tier and the rule that set it.

    The strictest matching rule wins. ``routine`` holds only for a path the
    class logic itself calls ``docs`` (on the docs allowlist and not a
    code-docs, CI, pin, test or Core classifier path); anywhere else a routine
    rule is raised to the repository default.
    """

    matched = [rule for rule in audit.rules if _matches(path, rule.paths)]
    if not matched:
        return audit.default, f"default {audit.default}"
    top = max(matched, key=lambda rule: TIER_RANK[rule.tier])
    label = f"{top.tier}: {top.why}"
    if top.tier == "routine":
        pr_class, _ = path_class(Entry(path, REGULAR_FILE, REGULAR_FILE), policy)
        if pr_class != "docs":
            return (
                audit.default,
                f"default {audit.default} (routine refused: class {pr_class})",
            )
    return top.tier, label


def audit_intensity(
    config: Mapping[str, object], repository: str, paths: Sequence[str]
) -> Intensity:
    """The audit intensity of a change: pure and deterministic over its inputs.

    ``config`` is a loaded ``l9.pr-classes/v1`` document and ``paths`` the
    change's paths. The tier is the strictest over the paths; the decisive path
    is the first such path in sort order. It reads no file and runs no git.
    Size plays no part: a three-line change to a critical path outranks any
    change confined to standard paths. It fails closed upward: a malformed
    policy or an empty change is ``critical``. Advisory only: nothing in Core's
    CI acts on it, and ``mode`` and ``kill_switch`` do not affect it.
    """

    try:
        repositories = (
            config.get("repositories") if isinstance(config, Mapping) else None
        )
        if not isinstance(repositories, dict):
            raise ClassError("configuration has no repositories object")
        if not paths:
            raise ClassError("empty change")
        lowered = {str(name).lower(): str(name) for name in repositories}
        key = lowered.get(repository.lower(), "")
        entry = repositories.get(key) if key else None
        if not key or not isinstance(entry, dict) or "audit_intensity" not in entry:
            return Intensity(
                tier=UNDECLARED_TIER,
                rule="undeclared",
                reason=f"{repository} declares no audit_intensity",
            )
        policy = _policy(key, entry)
        audit = _audit_policy(key, entry["audit_intensity"])
        verdicts = {
            path: _path_tier(path, policy, audit) for path in sorted(set(paths))
        }
    except ClassError as error:
        return Intensity(tier="critical", rule="fail-closed", reason=str(error))
    strictest = max(verdicts.values(), key=lambda verdict: TIER_RANK[verdict[0]])[0]
    decisive = min(
        path for path, verdict in verdicts.items() if verdict[0] == strictest
    )
    return Intensity(
        tier=strictest,
        rule=verdicts[decisive][1],
        path=decisive,
        reason=f"{decisive}: {verdicts[decisive][1]}",
    )


# --- git ---------------------------------------------------------------------


def _git(root: Path, *args: str) -> bytes:
    # A fixed git argv, never a shell; every revision is checked by _commit.
    completed = subprocess.run(  # noqa: S603
        ["git", "-C", str(root), *args],
        check=False,
        capture_output=True,
    )
    if completed.returncode != 0:
        raise ClassError(f"git {args[0]} exited {completed.returncode}")
    return completed.stdout


def _commit(root: Path, sha: str, name: str) -> str:
    if not SHA.match(sha) or not sha.strip("0"):
        raise ClassError(f"{name} {sha!r} is not a full commit id")
    try:
        _git(root, "cat-file", "-e", f"{sha}^{{commit}}")
    except ClassError:
        raise ClassError(f"{name} {sha} is not in this clone") from None
    return sha


#: Seconds for the base fetch (CI-CLASS-BASE-FETCH); the class step bounds the
#: whole classifier as well.
BASE_FETCH_TIMEOUT = 45


def _fetch_base(root: Path, sha: str) -> None:
    """Fetch the event's base commit into the clone, or refuse with the exit code.

    The analyze job checks out the merge revision at depth 2, so it holds the
    merge commit's first parent: the base tip when GitHub built the merge ref.
    When the base branch moved between the event and that build, the event's
    base sha is another commit and is not in the clone (CG #1372 bc65e94b).
    """
    # A fixed git argv, never a shell; ``sha`` is a checked full commit id.
    try:
        completed = subprocess.run(  # noqa: S603
            [
                "git",
                "-C",
                str(root),
                "-c",
                "protocol.version=2",
                "-c",
                "http.lowSpeedLimit=1000",
                "-c",
                "http.lowSpeedTime=20",
                "fetch",
                "--no-tags",
                "--depth=1",
                "origin",
                sha,
            ],
            check=False,
            capture_output=True,
            timeout=BASE_FETCH_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise ClassError("base fetch failed: timed out") from None
    except OSError as error:
        raise ClassError(f"base fetch failed: {error.__class__.__name__}") from None
    if completed.returncode != 0:
        raise ClassError(f"base fetch failed: {completed.returncode}")


def _base_commit(root: Path, sha: str) -> str:
    """The base commit, fetched first when the clone does not hold it."""
    try:
        return _commit(root, sha, "base")
    except ClassError as error:
        if not str(error).endswith("is not in this clone"):
            raise
    _fetch_base(root, sha)
    return _commit(root, sha, "base")


def diff_entries(root: Path, base: str, head: str) -> list[Entry]:
    raw = _git(
        root, "diff", "--raw", "--no-renames", "--no-abbrev", "-z", base, head, "--"
    )
    fields = raw.split(b"\0")
    entries: list[Entry] = []
    index = 0
    while index < len(fields) and fields[index]:
        meta = fields[index].decode("ascii")
        if not meta.startswith(":") or index + 1 >= len(fields):
            raise ClassError("unparseable git diff --raw record")
        parts = meta[1:].split()
        if len(parts) < 5:
            raise ClassError("unparseable git diff --raw record")
        try:
            path = fields[index + 1].decode("utf-8")
        except UnicodeDecodeError:
            raise ClassError("a changed path is not UTF-8") from None
        entries.append(Entry(path=path, src_mode=parts[0], dst_mode=parts[1]))
        index += 2
    return entries


def _tree(root: Path, head: str) -> list[str]:
    listing = _git(root, "ls-tree", "-r", "--name-only", "-z", head)
    return [item.decode("utf-8", "replace") for item in listing.split(b"\0") if item]


def _blob(root: Path, head: str, path: str) -> bytes:
    return _git(root, "cat-file", "blob", f"{head}:{path}")


# --- classification ----------------------------------------------------------


def path_class(entry: Entry, policy: Policy) -> tuple[str, str]:
    """Class of one changed path before the docs-only content checks."""

    mode = _irregular(entry)
    if mode:
        return "code", f"mode {mode} is not a regular non-executable file"
    path = entry.path
    if _matches(path, CORE_CODE_GLOBS):
        return "code", "Core code-docs or classifier source"
    if _matches(path, policy.code_docs):
        return "code", "declared code-docs"
    if _matches(path, CI_GLOBS):
        return "ci", "workflow, action, .l9 or make file"
    if PIN_PATTERN.search(path):
        return "pin", "dependency manifest or lockfile"
    if _matches(path, policy.test_roots):
        return "tests", "declared test root"
    if _matches(path, policy.docs_allowlist):
        if not DOC_FILE.search(path):
            return "code", "not a documentation file type"
        return "docs", "docs allowlist"
    return "code", "not on the docs allowlist"


def _docs_refusals(root: Path, head: str, docs: Sequence[Entry]) -> dict[str, str]:
    """Docs-allowlisted paths that something executes, imports or names."""

    if not docs:
        return {}
    tracked = _tree(root, head)
    packages = {
        str(Path(path).parent) for path in tracked if Path(path).name == "__init__.py"
    }
    references = [path for path in tracked if _matches(path, REFERENCE_GLOBS)]
    texts = [_blob(root, head, path).decode("utf-8", "replace") for path in references]
    refused: dict[str, str] = {}
    for entry in docs:
        path = entry.path
        parents = {str(parent) for parent in Path(path).parents if str(parent) != "."}
        if parents & packages:
            refused[path] = "under a Python package"
            continue
        if any(path in text for text in texts):
            refused[path] = "named by a workflow, action or make file"
            continue
        if entry.dst_mode != ABSENT and _blob(root, head, path)[:2] == b"#!":
            refused[path] = "starts with a shebang"
    return refused


def _irregular(entry: Entry) -> str:
    """The first mode that is not a regular non-executable file, or ``""``."""

    for mode in (entry.src_mode, entry.dst_mode):
        if mode not in (REGULAR_FILE, ABSENT):
            return mode
    return ""


def _language(path: str, analysed: frozenset[str]) -> str:
    """The CodeQL language a changed path counts as, or ``""``."""

    for language, pattern in CODEQL_TOUCH:
        if pattern.search(path):
            return language
    for language, _, data in CODEQL_DATA:
        if language in analysed and data.search(path):
            return f"{language} (configuration its extractor or queries read)"
    return ""


def codeql_decision(root: Path, head: str, entries: Sequence[Entry]) -> tuple[str, str]:
    if not entries:
        return "full", "empty diff"
    for entry in entries:
        mode = _irregular(entry)
        if mode:
            return "full", f"{entry.path}: mode {mode}"
    tracked = _tree(root, head)
    analysed = frozenset(
        language
        for language, source, _ in CODEQL_DATA
        if any(source.search(path) for path in tracked)
    )
    for entry in entries:
        language = _language(entry.path, analysed)
        if language:
            return "full", f"{entry.path} is {language}"
    return "short", "no analysed-language file changed"


def _class_of_diff(
    root: Path, policy: Policy, base: str, head: str, result: Result
) -> list[Entry]:
    """Fill the class, reason and path evidence; return the diff's entries."""

    head = _commit(root, head, "head")
    base = _base_commit(root, base)
    entries = diff_entries(root, base, head)
    if not entries:
        raise ClassError("empty diff")
    paths = sorted(entry.path for entry in entries)
    result.count = len(paths)
    result.digest = hashlib.sha256("\0".join(paths).encode("utf-8")).hexdigest()
    verdicts = {entry.path: path_class(entry, policy) for entry in entries}
    docs = [entry for entry in entries if verdicts[entry.path][0] == "docs"]
    for path, why_not in _docs_refusals(root, head, docs).items():
        verdicts[path] = ("code", why_not)
    strictest = max(verdicts.values(), key=lambda verdict: RANK[verdict[0]])[0]
    decisive = min(
        path for path, verdict in verdicts.items() if verdict[0] == strictest
    )
    result.pr_class = strictest
    result.decisive = decisive
    if strictest == "docs":
        result.reason = "all paths allowlisted"
    else:
        result.reason = f"{decisive}: {verdicts[decisive][1]}"
    return entries


def _apply_labels(result: Result, labels: Sequence[str]) -> None:
    """A label only raises: ``ci:full`` forces ``code``; other ``ci:`` labels are noted."""

    if RAISING_LABEL in labels:
        if result.pr_class != "code":
            result.notes.append(
                f"label {RAISING_LABEL} raised {result.pr_class} to code"
            )
            result.pr_class = "code"
            result.reason = f"label {RAISING_LABEL}"
        result.codeql, result.codeql_reason = "full", f"label {RAISING_LABEL}"
    for label in labels:
        if label.startswith("ci:") and label != RAISING_LABEL:
            result.notes.append(
                f"label {label} ignored: a label can only raise the class"
            )


def classify(
    root: Path,
    config_path: Path,
    repository: str,
    event: str,
    base: str,
    head: str,
    labels: Sequence[str] = (),
) -> Result:
    result = Result()
    try:
        config = load_config(config_path)
        policy, why = resolve_policy(config, repository)
        result.mode = policy.mode
        result.rules = rules_digest(policy)
        if policy.mode == "off":
            result.reason = why
            result.codeql_reason = why
            return result
        if event not in CLASSED_EVENTS:
            raise ClassError(f"event {event!r} is not classed")
        entries = _class_of_diff(root, policy, base, head, result)
        result.codeql, result.codeql_reason = codeql_decision(root, head, entries)
        _apply_labels(result, labels)
    except ClassError as error:
        return Result(
            mode=result.mode,
            notes=result.notes,
            reason=str(error),
            codeql_reason=str(error),
        )
    if policy.mode == "on":
        result.lean = result.pr_class == "docs"
    else:
        # Shadow: everything runs in full; what `on` would have decided is
        # recorded beside it, for the shadow canary to compare with the full
        # run (spec section 8.2).
        result.would_lean = result.pr_class == "docs"
        result.would_codeql = result.codeql
        result.notes.append(
            f"shadow: would be lean={'true' if result.would_lean else 'false'} "
            f"codeql={result.would_codeql}; ran full"
        )
        result.codeql = "full"
        result.codeql_reason = f"shadow: would be {result.codeql_reason}"
    return result


#: The jobs whose steps a class can act on: ``analyze`` gates its lean branch
#: on ``lean``, and ``codeql`` its short step on ``codeql``. Every other job
#: runs its full body in every mode, so its effect is always ``full``.
ACTING_JOBS = frozenset({"analyze", "codeql"})


def _acts(job: str, lean: bool, codeql: str) -> bool:
    if job == "codeql":
        return codeql == "short"
    return job in ACTING_JOBS and lean


def summary_line(job: str, result: Result) -> str:
    acting = _acts(job, result.lean, result.codeql)
    effect = "not applicable" if acting else "full"
    if result.mode == "shadow":
        would = _acts(job, result.would_lean, result.would_codeql)
        effect += f" (shadow: would be {'not applicable' if would else 'full'})"
    line = (
        f"- {job}: class=`{result.pr_class}` ({_line(result.reason) or 'no reason'}); "
        f"pr_classes `{result.mode}`; {effect}"
    )
    if job == "codeql":
        line += f"; CodeQL `{result.codeql}` ({_line(result.codeql_reason)})"
    if result.count:
        line += f"; {result.count} path(s), sha256 `{result.digest[:16]}`"
    return line


def event_base_and_labels(path: Path, event: str) -> tuple[str, list[str]]:
    """The base revision and label names the event payload carries."""

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ClassError("the event payload is unreadable") from None
    if not isinstance(payload, dict):
        raise ClassError("the event payload is not an object")
    if event == "pull_request":
        request = payload.get("pull_request")
        if not isinstance(request, dict):
            raise ClassError("the pull_request payload carries no pull request")
        base = (request.get("base") or {}).get("sha", "")
        labels = [
            str(label["name"])
            for label in request.get("labels") or []
            if isinstance(label, dict) and isinstance(label.get("name"), str)
        ]
        return str(base or ""), labels
    if event == "merge_group":
        group = payload.get("merge_group")
        if not isinstance(group, dict):
            raise ClassError("the merge_group payload carries no merge group")
        return str(group.get("base_sha") or ""), []
    return "", []


def main(
    environ: Mapping[str, str] | None = None,
    *,
    config: Path = CONFIG,
    root: Path | None = None,
) -> int:
    """Class this run from the class step's environment; always exits 0.

    Every input is the step's environment, never argv: ``PR_CLASS_JOB``,
    ``REPOSITORY``, ``EVENT_NAME``, ``REVISION`` (``github.sha``), and the
    runner's own ``GITHUB_SHA`` and ``GITHUB_EVENT_PATH``. ``PR_CLASS_OUTPUT``
    names the file that receives the ``key=value`` lines. The configuration is
    the ``.l9/pr-classes.json`` beside this module's ``tools/`` directory.
    """

    env = os.environ if environ is None else environ
    job = env.get("PR_CLASS_JOB", "") or "unknown"
    try:
        event = env.get("EVENT_NAME", "")
        head = env.get("REVISION", "")
        if head != env.get("GITHUB_SHA", ""):
            raise ClassError("the evaluated revision is not this run's own revision")
        payload = env.get("GITHUB_EVENT_PATH", "")
        if not payload:
            raise ClassError("the event payload path is not set")
        base, labels = event_base_and_labels(Path(payload), event)
        result = classify(
            Path.cwd() if root is None else root,
            config,
            env.get("REPOSITORY", ""),
            event,
            base,
            head,
            labels,
        )
    except ClassError as error:
        result = Result(reason=str(error))
        result.codeql_reason = result.reason
    # Fail closed upward, never to a failure: any other error is class code too.
    except Exception as error:  # noqa: BLE001
        result = Result(reason=f"classifier error: {error.__class__.__name__}: {error}")
        result.codeql_reason = result.reason
    outputs = result.outputs()
    output = env.get("PR_CLASS_OUTPUT", "")
    if output:
        with Path(output).open("a", encoding="utf-8") as stream:
            for key, value in outputs.items():
                stream.write(f"{key}={value}\n")
    print(f"CI-CLASS {job}: " + " ".join(f"{k}={v}" for k, v in outputs.items()))
    for note in result.notes:
        print(f"CI-CLASS {job}: {note}")
    print("SUMMARY " + summary_line(job, result))
    return 0


if __name__ == "__main__":
    sys.exit(main())

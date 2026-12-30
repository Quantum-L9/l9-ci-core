"""``l9.bindings/v1``: the consumer edge, declared.

A binding is one consumer's statement that it depends on one producer's
release channel, where the resolved identity is written, and what must happen
before that statement may change. The schema is closed: an unknown key fails,
because a binding that silently ignores a policy key is worse than no binding.

The file lives in the consumer (``.l9/bindings.yaml``). Since MC-A414 it is
optional: Core's organization policy (``.l9/binding-defaults.yaml``, read by
``defaults.py``) derives the edges a consumer's own workflows and lock file
show, and this file only overrides a derived binding (same id, or the same
edge) or opts out of one (``defaults.opt_out``). Nothing is inferred from a
human's memory: every edge is either declared here or derived by that policy.
"""

from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass, field, replace
from typing import Any

import yaml

SCHEMA = "l9.bindings/v1"
PATH = pathlib.Path(".l9/bindings.yaml")

CORE_REF = "core-ref"
# Core's own self-pins (``uses: Quantum-L9/l9-ci-core/.github/actions/<x>@<sha>``
# in Core's workflows), advanced to the Core main revision whose runtime the
# qualified one lacks (core_ref.self_candidate), on a pull request the promotion
# canary must pass. Core alone may declare it (AGENTS.md §84).
CORE_SELF = "core-self"
# A pin written as the value of a workflow ``env:`` key (workflow- or
# job-level): the commit or tag a workflow checks a producer out at
# (tools/l9_bindings/workflow_env.py). Never auto-merged.
WORKFLOW_ENV = "workflow-env"
# A reusable-workflow ``uses:`` pin on a non-Core producer, moved with the
# same-revision input its job passes (tools/l9_bindings/workflow_ref.py).
WORKFLOW_REF = "workflow-ref"
# Source files a consumer commits as a copy of a producer's
# (tools/l9_bindings/vendored.py). Core's policy alone declares it, so it is not
# in CLASSES: a consumer file that names it is refused like any unknown class.
VENDORED = "vendored"
CLASSES = (
    "library",
    "deployed",
    "contract",
    CORE_REF,
    WORKFLOW_ENV,
    WORKFLOW_REF,
    CORE_SELF,
)
# The value a workflow-env binding writes: the release's full 40-hex commit, or
# its release tag (vMAJOR.MINOR.PATCH).
FORM_COMMIT = "commit"
FORM_TAG = "tag"
FORMS = (FORM_COMMIT, FORM_TAG)
_ENV_TARGET_KEYS = {"file", "key", "job"}
_ENV_KEY = re.compile(r"^[A-Za-z_]\w*$", re.ASCII)
_JOB_ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_WORKFLOW_FILE = re.compile(r"^\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml$")
_CALL_KEYS = {"job", "workflow", "input"}
_BRANCH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
# The one producer a core-ref binding may name: it pins Core's own reusable
# workflows and actions in a consumer workflow (tools/l9_bindings/core_ref.py).
CORE_REPOSITORY = "Quantum-L9/l9-ci-core"
#: Classes whose proposal auto-merges unless the binding opts out (MC-A545).
#: A contract does only when the binding says ``auto_merge: true``: its pin may
#: carry prose a field rewrite cannot regenerate, so the consumer decides, and
#: its proof must be green. A deployed binding opens no pull request.
AUTO_MERGE_DEFAULT_CLASSES = frozenset(
    {"library", "core-ref", "workflow-env", CORE_SELF}
)
#: The one proof a core-self binding names: the promotion canary, which judges
#: the candidate pins against the fleet before they merge (AGENTS.md §40).
CORE_SELF_PROOF = ".github/workflows/promotion-canary.yml"
#: Repositories whose engine proposals are never merged by the engine, whatever
#: the binding says: their merges are reserved to the Founder (MC-A545). A
#: proposal there stops at green and waits (converge.py _merge_ready).
#: Quantum-L9/Cursor-Governance left this set on 2026-12-24 (founder decision,
#: AGENTS.md section 91): the engine merges its own proposal there once green.
HELD_REPOSITORIES = frozenset({"quantum-l9/.github"})
#: Repositories whose bindings always move by pull request, whatever the
#: organization's delivery policy says. A direct commit runs no CI, and the
#: founder admitted the engine's own merges in Cursor-Governance only once every
#: test passed.
PULL_REQUEST_REPOSITORIES = HELD_REPOSITORIES | {"quantum-l9/cursor-governance"}
FIELD_NAMES = ("version", "revision", "digest", "revision_note")

_TOP_KEYS = {"schema", "consumer", "bindings", "defaults"}
_DEFAULTS_KEYS = {"opt_out"}
_BINDING_KEYS = {
    "id",
    "producer",
    "channel",
    "class",
    "description",
    "file",
    "fields",
    "lock",
    "package",
    "refresh",
    "artifact",
    "environment",
    "proof",
    "policy",
    "version_source",
    "env",
    "form",
    "call",
    "also",
    "evidence",
}
_POLICY_KEYS = {"auto_pr", "auto_merge", "requires_proof"}

# Where a binding's target version comes from. Absent, it is the newest release
# in the producer's channel (the engine's original behaviour). ``deployed-
# readiness`` follows what is actually deployed: the version a producer's
# readiness endpoint reports. It is deliberately NOT named ``deployed``: that
# word is already a binding *class* meaning the opposite direction (the
# consumer asks l9-deploy to deploy a release, dispatch.py). A version source
# follows a deployment; it never requests one.
DEPLOYED_READINESS = "deployed-readiness"
# ``core-qualified`` is the revision Core main has qualified for its own fleet:
# the one full SHA every Core pin in Core main's org-ci.yml names, proven an
# ancestor of main (core_ref.qualified_revision). It takes no other key, and it
# is the only source a core-ref binding accepts: Core selects the revision, the
# consumer never does (release-plane core_revision_selection_allowed: false).
CORE_QUALIFIED = "core-qualified"
# ``producer-head`` is the full SHA the producer's declared branch names when
# the engine runs (workflow_ref.observe): an observed revision, recorded as
# such in the verdict and the pull request. It is the source of a workflow-ref
# binding only; a qualified-release kind can sit beside it later.
PRODUCER_HEAD = "producer-head"
# ``callee-last-change`` is the newest commit of the producer's declared branch
# (first parent) that changed the called workflow file
# (workflow_ref.last_change), so a producer commit that leaves the file alone
# moves no consumer. A workflow-ref source only, always delivered as a pull
# request (converge._pull_only).
CALLEE_LAST_CHANGE = "callee-last-change"
#: The two sources of a workflow-ref binding; each names a producer branch.
WORKFLOW_REF_SOURCES = (PRODUCER_HEAD, CALLEE_LAST_CHANGE)
# ``core-candidate`` is the Core main commit whose runtime differs from the
# revision Core's own pins name (core_ref.self_candidate): never the qualified
# revision itself, which those pins define. The source of a core-self binding
# only; the promotion canary on its proposal is what qualifies it.
CORE_CANDIDATE = "core-candidate"
VERSION_SOURCE_KINDS = (
    DEPLOYED_READINESS,
    CORE_QUALIFIED,
    PRODUCER_HEAD,
    CALLEE_LAST_CHANGE,
    CORE_CANDIDATE,
)
_VERSION_SOURCE_KEYS = {"kind", "url", "field", "environment", "branch"}
_CORE_QUALIFIED_KEYS = {"kind"}
_ENVIRONMENT = re.compile(r"^[a-z0-9][a-z0-9-]*$")

_SLUG = re.compile(r"^[a-z][a-z0-9-]*$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_CHANNEL = re.compile(r"^v[0-9]+$")
_DOTTED = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$")


class BindingsInvalid(Exception):
    """The declared edge set cannot be trusted, so nothing may act on it."""


@dataclass(frozen=True)
class Rejected:
    """One declared binding the closed schema refused (BINDING-ISOLATE).

    The rest of the file is trusted: it parsed, it names the right schema and
    consumer, and no id is declared twice. Only this entry is untrusted, so
    only this entry stops; it is reported as ``invalid`` by name and reason and
    makes the run exit non-success (converge.main). Nothing in it is ever
    acted on, and an unknown key is never ignored.

    ``id`` is the declared id when the entry names a well-formed one (else
    ``None``); ``producer`` is the declared producer when it is a string, so an
    organization default this entry may have overridden is held, not
    substituted (defaults.resolve).
    """

    label: str
    reason: str
    id: str | None = None
    producer: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id or self.label,
            "producer": self.producer,
            "channel": None,
            "class": None,
            "state": "invalid",
            "current": None,
            "target": None,
            "tag": None,
            "commit": None,
            "environment": None,
            "request_id": None,
            "detail": self.reason,
        }


@dataclass(frozen=True)
class Field:
    """Every destination for one resolved identity value.

    A value frequently appears twice in a binding document — the version in a
    ``package_version`` field and again in a ``release_evidence`` block — and a
    rewrite that moves one and not the other leaves the document contradicting
    itself. The model therefore carries a tuple, and a drift check reads all of
    them.
    """

    paths: tuple[str, ...]
    template: str | None = None


#: Where a ``release_evidence`` value is read (``evidence.py``). Every source
#: is a fact the producer's release itself publishes; a value no source can
#: establish blocks the proposal, it is never guessed.
#:
#: * ``file.name`` / ``file.digest`` — the one published file ``match`` selects
#:   (default: the binding's ``artifact``) from the release's ``SHA256SUMS`` or
#:   ``l9-release.json`` ``files``, which must also be a release asset whose
#:   GitHub digest, when GitHub reports one, is the same.
#: * ``tag.object`` — the annotated tag object the release tag names.
#: * ``run.id`` — the one successful run of the producer's ``workflow`` at the
#:   release commit.
#: * ``template`` — a string framing release facts (tag, commit, object,
#:   version, channel); it must name at least one.
EVIDENCE_SOURCES = ("file.name", "file.digest", "tag.object", "run.id", "template")
_EVIDENCE_KEYS = {"source", "match", "workflow", "template"}
_TEMPLATE_TOKENS = {"tag", "commit", "object", "version", "channel"}


@dataclass(frozen=True)
class Evidence:
    """One derived ``release_evidence`` value: where it is written, where read."""

    path: str
    source: str
    match: str | None = None
    workflow: str | None = None
    template: str | None = None


@dataclass(frozen=True)
class VersionSource:
    """Where the target version is read, when it is not the channel head.

    ``url`` is an HTTPS readiness endpoint that answers JSON without
    authentication; ``field`` is the dotted path of the version string in it.
    ``environment``, when declared, names the deployment the endpoint reports,
    so an ``l9.deployed.v1`` event for another environment does not select
    this binding.
    """

    kind: str
    url: str = ""
    field: str = ""
    environment: str | None = None
    #: producer-head and callee-last-change only: the producer branch followed.
    branch: str = ""


@dataclass(frozen=True)
class Call:
    """workflow-ref only: the job's ``uses:`` call and its same-revision input.

    ``input`` is ``None`` when the call passes no revision: only ``uses:`` moves.
    """

    job: str
    workflow: str
    input: str | None = None


@dataclass(frozen=True)
class EnvTarget:
    """One ``env:`` key a workflow-env binding writes.

    ``job`` names the job whose ``env:`` holds the key; ``None`` is the
    workflow-level ``env:``. A step-level ``env:`` is never a target.
    """

    file: str
    key: str
    job: str | None = None

    @property
    def label(self) -> str:
        scope = f"jobs.{self.job}.env" if self.job else "env"
        return f"{self.file} {scope}.{self.key}"


@dataclass(frozen=True)
class Policy:
    auto_pr: bool
    auto_merge: bool
    requires_proof: bool


@dataclass(frozen=True)
class Binding:
    id: str
    producer: str
    channel: str
    klass: str
    policy: Policy
    description: str = ""
    file: str | None = None
    fields: dict[str, Field] = field(default_factory=dict)
    lock: str | None = None
    package: str | None = None
    refresh: str | None = None
    artifact: str | None = None
    environment: str | None = None
    proof: str | None = None
    version_source: VersionSource | None = None
    #: workflow-env only: every env key the binding moves, together.
    env: tuple[EnvTarget, ...] = ()
    #: workflow-env only: ``commit`` or ``tag``.
    form: str | None = None
    #: workflow-ref only: the reusable-workflow call and its paired input, if any.
    call: Call | None = None
    #: workflow-ref only: further calls of ``file`` that move with ``call``.
    also: tuple[Call, ...] = ()
    #: contract only: release evidence derived beside the pin (``evidence.py``).
    evidence: tuple[Evidence, ...] = ()
    #: vendored only: the paths the consumer copies from the producer, together.
    paths: tuple[str, ...] = ()

    @property
    def producer_url(self) -> str:
        return f"https://github.com/{self.producer}.git"

    @property
    def calls(self) -> tuple[Call, ...]:
        """workflow-ref: every call the binding moves, ``call`` first."""
        return () if self.call is None else (self.call, *self.also)


@dataclass(frozen=True)
class Bindings:
    consumer: str
    bindings: tuple[Binding, ...]
    #: Ids of organization-default bindings this consumer declines (defaults.py).
    opt_out: tuple[str, ...] = ()
    #: Declared bindings the schema refused; each is reported, none is acted on.
    rejected: tuple[Rejected, ...] = ()

    def by_id(self, identifier: str) -> Binding:
        for binding in self.bindings:
            if binding.id == identifier:
                return binding
        raise BindingsInvalid(f"no binding {identifier!r} is declared")


def _fail(where: str, message: str) -> BindingsInvalid:
    return BindingsInvalid(f"{where}: {message}")


def _string(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _fail(where, "must be a non-empty string")
    return value.strip()


def _boolean(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise _fail(where, "must be true or false")
    return value


def _fields(raw: object, where: str) -> dict[str, Field]:
    if not isinstance(raw, dict) or not raw:
        raise _fail(where, "must be a non-empty mapping")
    unknown = sorted(set(raw) - set(FIELD_NAMES))
    if unknown:
        raise _fail(where, f"names unknown field(s) {unknown}")
    parsed: dict[str, Field] = {}
    for name, value in raw.items():
        at = f"{where}.{name}"
        if isinstance(value, (str, list)):
            parsed[name] = Field(paths=_paths(value, at))
            continue
        if not isinstance(value, dict):
            raise _fail(at, "must be a dotted path or a mapping with path")
        extra = sorted(set(value) - {"path", "template"})
        if extra:
            raise _fail(at, f"names unknown key(s) {extra}")
        paths = _paths(value.get("path"), f"{at}.path")
        template = value.get("template")
        if template is not None:
            template = _string(template, f"{at}.template")
            if name not in ("revision_note", "digest"):
                raise _fail(at, "only revision_note and digest accept a template")
            # A digest template only frames the published digest, e.g.
            # "sha256:{digest}"; it cannot mix in another release fact.
            known = (
                {"digest"}
                if name == "digest"
                else {"tag", "commit", "object", "version", "channel"}
            )
            used = {token for token in known if "{" + token + "}" in template}
            unknown_tokens = set(re.findall(r"\{([a-z_]+)\}", template)) - known
            if unknown_tokens:
                raise _fail(
                    at, f"template names unknown token(s) {sorted(unknown_tokens)}"
                )
            if not used:
                raise _fail(at, "template names no known token")
        parsed[name] = Field(paths=paths, template=template)
    return parsed


def _evidence(raw: object, where: str) -> tuple[Evidence, ...]:
    """``{dotted path: {source, match?, workflow?, template?}}``, in order."""
    if not isinstance(raw, dict) or not raw:
        raise _fail(where, "must be a non-empty mapping of dotted path to source")
    parsed: list[Evidence] = []
    for path, value in raw.items():
        at = f"{where}.{path}"
        if not isinstance(path, str) or not _DOTTED.match(path):
            raise _fail(at, "is not a dotted path")
        if not isinstance(value, dict):
            raise _fail(at, "must be a mapping with source (or template)")
        extra = sorted(set(value) - _EVIDENCE_KEYS)
        if extra:
            raise _fail(at, f"names unknown key(s) {extra}")
        template = value.get("template")
        source = value.get("source", "template" if template is not None else None)
        source = _string(source, f"{at}.source")
        if source not in EVIDENCE_SOURCES:
            raise _fail(f"{at}.source", f"must be one of {list(EVIDENCE_SOURCES)}")
        match = _string(value["match"], f"{at}.match") if "match" in value else None
        workflow = (
            _string(value["workflow"], f"{at}.workflow")
            if "workflow" in value
            else None
        )
        if match is not None and not source.startswith("file."):
            raise _fail(f"{at}.match", "only a file.name or file.digest source matches")
        if (workflow is None) != (source != "run.id"):
            raise _fail(at, "a run.id source, and only it, names a workflow")
        if workflow is not None and not _WORKFLOW_FILE.match(workflow):
            raise _fail(f"{at}.workflow", "must be a .github/workflows/*.yml path")
        if (template is None) != (source != "template"):
            raise _fail(at, "a template source, and only it, names a template")
        if template is not None:
            template = _string(template, f"{at}.template")
            tokens = set(re.findall(r"\{([a-z_]+)\}", template))
            if tokens - _TEMPLATE_TOKENS:
                raise _fail(
                    f"{at}.template",
                    f"names unknown token(s) {sorted(tokens - _TEMPLATE_TOKENS)}",
                )
            if not tokens:
                # A constant is a consumer's statement, not release evidence:
                # nothing would move it when the release does.
                raise _fail(f"{at}.template", "names no release token")
        parsed.append(
            Evidence(
                path=path,
                source=source,
                match=match,
                workflow=workflow,
                template=template,
            )
        )
    return tuple(parsed)


def _paths(raw: object, where: str) -> tuple[str, ...]:
    if isinstance(raw, str):
        return (_string(raw, where),)
    if isinstance(raw, list) and raw:
        return tuple(
            _string(entry, f"{where}[{index}]") for index, entry in enumerate(raw)
        )
    raise _fail(where, "must be a dotted path or a non-empty list of them")


def _version_source(raw: object, where: str) -> VersionSource:
    if not isinstance(raw, dict):
        raise _fail(where, "must be a mapping")
    unknown = sorted(set(raw) - _VERSION_SOURCE_KEYS)
    if unknown:
        raise _fail(where, f"names unknown key(s) {unknown}")
    kind = _string(raw.get("kind"), f"{where}.kind")
    if kind not in VERSION_SOURCE_KINDS:
        raise _fail(f"{where}.kind", f"must be one of {list(VERSION_SOURCE_KINDS)}")
    if kind in (CORE_QUALIFIED, CORE_CANDIDATE):
        extra = sorted(set(raw) - _CORE_QUALIFIED_KEYS)
        if extra:
            raise _fail(where, f"a {kind} source takes no key {extra}")
        return VersionSource(kind=kind)
    if kind in WORKFLOW_REF_SOURCES:
        extra = sorted(set(raw) - {"kind", "branch"})
        if extra:
            raise _fail(where, f"a {kind} source takes no key {extra}")
        branch = _string(raw.get("branch"), f"{where}.branch")
        if not _BRANCH.match(branch) or ".." in branch:
            raise _fail(f"{where}.branch", f"{branch!r} is not a branch name")
        return VersionSource(kind=kind, branch=branch)
    if "branch" in raw:
        raise _fail(
            where, f"branch is a key of a {' or '.join(WORKFLOW_REF_SOURCES)} source"
        )
    url = _string(raw.get("url"), f"{where}.url")
    if not url.startswith("https://") or "@" in url.split("/")[2]:
        raise _fail(f"{where}.url", "must be an https:// URL with no credentials")
    field_path = _string(raw.get("field"), f"{where}.field")
    if not _DOTTED.match(field_path):
        raise _fail(f"{where}.field", f"{field_path!r} is not a dotted path")
    environment = None
    if "environment" in raw:
        environment = _string(raw["environment"], f"{where}.environment")
        if not _ENVIRONMENT.match(environment):
            raise _fail(f"{where}.environment", "must match ^[a-z0-9][a-z0-9-]*$")
    return VersionSource(kind=kind, url=url, field=field_path, environment=environment)


def _policy(raw: object, klass: str, where: str) -> Policy:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise _fail(where, "must be a mapping")
    unknown = sorted(set(raw) - _POLICY_KEYS)
    if unknown:
        raise _fail(where, f"names unknown key(s) {unknown}")
    auto_pr = _boolean(raw.get("auto_pr", klass != "deployed"), f"{where}.auto_pr")
    # MC-A545, Founder ruling 2026-12-16 (verbatim: "Repo specific: false / Org
    # wide: true / Reduce friction: true / Close autonomous dependency updating
    # loop: true"): every class that opens a pull request auto-merges by
    # default; a binding opts out with an explicit `auto_merge: false`. The
    # merge itself is gated mechanically in converge.py (_merge_ready): green
    # required checks on the live head, current with its base, the proof when
    # required, equal core-ref pins, and never in a held repository.
    auto_merge = _boolean(
        raw.get("auto_merge", auto_pr and klass in AUTO_MERGE_DEFAULT_CLASSES),
        f"{where}.auto_merge",
    )
    requires_proof = _boolean(
        raw.get("requires_proof", klass == "contract"), f"{where}.requires_proof"
    )
    if klass == "contract" and not requires_proof:
        raise _fail(where, "a contract binding always requires its proof")
    if klass == "deployed" and auto_pr:
        raise _fail(where, "a deployed binding has no pull request; it dispatches")
    if klass == WORKFLOW_ENV and requires_proof:
        raise _fail(where, "a workflow-env binding names no proof workflow")
    return Policy(auto_pr=auto_pr, auto_merge=auto_merge, requires_proof=requires_proof)


def _binding(raw: object, position: int) -> Binding:
    where = f"bindings[{position}]"
    if not isinstance(raw, dict):
        raise _fail(where, "must be a mapping")
    unknown = sorted(set(raw) - _BINDING_KEYS)
    if unknown:
        raise _fail(where, f"names unknown key(s) {unknown}")
    identifier = _string(raw.get("id"), f"{where}.id")
    if not _SLUG.match(identifier):
        raise _fail(f"{where}.id", "must match ^[a-z][a-z0-9-]*$")
    where = f"bindings[{identifier}]"
    producer = _string(raw.get("producer"), f"{where}.producer")
    if not _REPO.match(producer):
        raise _fail(f"{where}.producer", "must be owner/name")
    channel = _string(raw.get("channel"), f"{where}.channel")
    if not _CHANNEL.match(channel):
        raise _fail(f"{where}.channel", "must be a major channel such as v1")
    klass = _string(raw.get("class"), f"{where}.class")
    if klass not in CLASSES:
        raise _fail(f"{where}.class", f"must be one of {list(CLASSES)}")
    policy = _policy(raw.get("policy"), klass, f"{where}.policy")
    description = raw.get("description") or ""
    if not isinstance(description, str):
        raise _fail(f"{where}.description", "must be a string")

    binding = Binding(
        id=identifier,
        producer=producer,
        channel=channel,
        klass=klass,
        policy=policy,
        description=description,
        file=_string(raw["file"], f"{where}.file") if "file" in raw else None,
        fields=_fields(raw["fields"], f"{where}.fields") if "fields" in raw else {},
        lock=_string(raw["lock"], f"{where}.lock") if "lock" in raw else None,
        package=_string(raw["package"], f"{where}.package")
        if "package" in raw
        else None,
        refresh=_string(raw["refresh"], f"{where}.refresh")
        if "refresh" in raw
        else None,
        artifact=_string(raw["artifact"], f"{where}.artifact")
        if "artifact" in raw
        else None,
        environment=_string(raw["environment"], f"{where}.environment")
        if "environment" in raw
        else None,
        proof=_string(raw["proof"], f"{where}.proof") if "proof" in raw else None,
        version_source=_version_source(raw["version_source"], f"{where}.version_source")
        if "version_source" in raw
        else None,
        env=_env_targets(raw["env"], f"{where}.env") if "env" in raw else (),
        form=_form(raw["form"], f"{where}.form") if "form" in raw else None,
        call=_call(raw["call"], f"{where}.call") if "call" in raw else None,
        also=_also(raw["also"], f"{where}.also") if "also" in raw else (),
        evidence=_evidence(raw["evidence"], f"{where}.evidence")
        if "evidence" in raw
        else (),
    )
    _check_class(binding, where)
    return binding


def _form(raw: object, where: str) -> str:
    value = _string(raw, where)
    if value not in FORMS:
        raise _fail(where, f"must be one of {list(FORMS)}")
    return value


def _env_targets(raw: object, where: str) -> tuple[EnvTarget, ...]:
    """The env keys a workflow-env binding moves, each named exactly once."""
    if not isinstance(raw, list) or not raw:
        raise _fail(where, "must be a non-empty list of {file, key, job?}")
    targets: list[EnvTarget] = []
    for index, entry in enumerate(raw):
        at = f"{where}[{index}]"
        target = _env_target(entry, at)
        if target in targets:
            raise _fail(at, f"names {target.label} twice")
        targets.append(target)
    return tuple(targets)


def _matching(raw: object, pattern: re.Pattern[str], where: str, what: str) -> str:
    value = _string(raw, where)
    if not pattern.match(value):
        raise _fail(where, f"must be {what}")
    return value


def _env_target(entry: object, at: str) -> EnvTarget:
    if not isinstance(entry, dict):
        raise _fail(at, "must be a mapping with file and key")
    unknown = sorted(set(entry) - _ENV_TARGET_KEYS)
    if unknown:
        raise _fail(at, f"names unknown key(s) {unknown}")
    file = _matching(
        entry.get("file"),
        _WORKFLOW_FILE,
        f"{at}.file",
        "a workflow file .github/workflows/<name>.yml",
    )
    key = _matching(
        entry.get("key"), _ENV_KEY, f"{at}.key", "an environment variable name"
    )
    job = (
        _matching(entry["job"], _JOB_ID, f"{at}.job", "a workflow job id")
        if "job" in entry
        else None
    )
    return EnvTarget(file=file, key=key, job=job)


def _check_workflow_env(binding: Binding, where: str) -> None:
    """A workflow-env binding: env keys in consumer workflows, moved together.

    It names its env targets and the form of the value, and nothing else that
    moves. The target comes from a qualified source only: the producer's
    channel head or the deployed-readiness release (each proven by the
    producer's tag), or, for Core alone, the revision Core main qualified —
    which is then the only source accepted, because a consumer never selects a
    Core revision (release-plane core_revision_selection_allowed: false).
    """
    if not binding.env or binding.form is None:
        raise _fail(where, "a workflow-env binding requires env and form")
    for name in (
        "file",
        "lock",
        "package",
        "refresh",
        "environment",
        "artifact",
        "proof",
    ):
        if getattr(binding, name) is not None:
            raise _fail(where, f"a workflow-env binding names env keys, not {name}")
    if binding.fields:
        raise _fail(where, "a workflow-env binding moves env values, not fields")
    source = binding.version_source
    core_qualified = source is not None and source.kind == CORE_QUALIFIED
    if binding.producer == CORE_REPOSITORY and not core_qualified:
        raise _fail(
            f"{where}.version_source",
            f"a workflow-env binding on {CORE_REPOSITORY} requires version_source "
            f"kind {CORE_QUALIFIED}: Core selects the revision, never the consumer",
        )
    if core_qualified and binding.producer != CORE_REPOSITORY:
        raise _fail(
            f"{where}.version_source",
            f"{CORE_QUALIFIED} qualifies {CORE_REPOSITORY} revisions only",
        )
    if core_qualified and binding.form != FORM_COMMIT:
        raise _fail(
            f"{where}.form",
            f"{CORE_QUALIFIED} names a commit, so the form must be {FORM_COMMIT}",
        )


def _call(raw: object, where: str) -> Call:
    if not isinstance(raw, dict):
        raise _fail(where, "must be a mapping with job, workflow and, if any, input")
    unknown = sorted(set(raw) - _CALL_KEYS)
    if unknown:
        raise _fail(where, f"names unknown key(s) {unknown}")
    return Call(
        job=_matching(raw.get("job"), _JOB_ID, f"{where}.job", "a workflow job id"),
        workflow=_matching(
            raw.get("workflow"),
            _WORKFLOW_FILE,
            f"{where}.workflow",
            "a producer workflow .github/workflows/<name>.yml",
        ),
        input=_matching(raw["input"], _JOB_ID, f"{where}.input", "an input id")
        if "input" in raw
        else None,
    )


def _also(raw: object, where: str) -> tuple[Call, ...]:
    if not isinstance(raw, list) or not raw:
        raise _fail(where, "must be a non-empty list of {job, workflow, input?}")
    return tuple(_call(entry, f"{where}[{index}]") for index, entry in enumerate(raw))


def _check_workflow_ref(binding: Binding, where: str) -> None:
    """A workflow-ref binding: non-Core reusable-workflow calls and their pairs.

    It names the consumer workflow (``file``), the call (``call``), any further
    calls of that file that move with it (``also``, each its own job) and an
    observed source (``producer-head`` or ``callee-last-change``); nothing else
    moves. Core's own pins belong to core-ref. Which edges may move is Core's policy, checked when the
    binding is evaluated (workflow_ref.admitted), not here.
    """
    if binding.producer == CORE_REPOSITORY:
        raise _fail(
            f"{where}.producer", f"{CORE_REPOSITORY} pins are a core-ref binding's"
        )
    if binding.file is None or not _WORKFLOW_FILE.match(binding.file):
        raise _fail(where, "a workflow-ref binding requires file, a workflow file")
    if binding.call is None:
        raise _fail(where, "a workflow-ref binding requires call")
    jobs = [call.job for call in binding.calls]
    twice = sorted({job for job in jobs if jobs.count(job) > 1})
    if twice:
        raise _fail(f"{where}.also", f"names job(s) {twice} twice; a job has one call")
    for name in ("lock", "package", "refresh", "environment", "artifact"):
        if getattr(binding, name) is not None:
            raise _fail(where, f"a workflow-ref binding names a call, not {name}")
    # The proof is the consumer workflow that exercises the proposed SHA on the
    # proposal's head (Meta: release.yml, which calls accept-fed-packets.yml).
    # With requires_proof the MC-A545 gate merges only once that workflow ran
    # green on the live head (converge._proof_refusal); the two go together.
    if binding.policy.requires_proof != (binding.proof is not None):
        raise _fail(
            where, "a workflow-ref binding declares proof and requires_proof together"
        )
    if binding.proof is not None and not _WORKFLOW_FILE.match(binding.proof):
        raise _fail(
            f"{where}.proof", "must be a workflow file .github/workflows/<name>.yml"
        )
    if binding.fields:
        raise _fail(where, "a workflow-ref binding moves a uses: pin, not fields")
    source = binding.version_source
    if source is None or source.kind not in WORKFLOW_REF_SOURCES:
        raise _fail(
            f"{where}.version_source",
            "a workflow-ref binding requires version_source kind "
            + " or ".join(WORKFLOW_REF_SOURCES),
        )


def _check_core_ref(binding: Binding, where: str) -> None:
    """A core-ref binding: Core's own pins in one consumer workflow.

    It names the workflow file and nothing else that moves; the revision is
    never the consumer's to choose, so a ``core-qualified`` version source is
    required and is the only one accepted. Which consumers and which Core
    surfaces may be moved is Core's release-plane decision, checked when the
    binding is evaluated (core_ref.narrowing), not here.
    """
    if binding.producer != CORE_REPOSITORY:
        raise _fail(f"{where}.producer", f"a core-ref binding names {CORE_REPOSITORY}")
    if not binding.file:
        raise _fail(where, "a core-ref binding requires file (the consumer workflow)")
    for name in ("lock", "package", "refresh", "environment", "artifact"):
        if getattr(binding, name) is not None:
            raise _fail(where, f"a core-ref binding names a workflow file, not {name}")
    if binding.fields:
        raise _fail(where, "a core-ref binding moves uses: pins, not document fields")
    source = binding.version_source
    if source is None or source.kind != CORE_QUALIFIED:
        raise _fail(
            f"{where}.version_source",
            f"a core-ref binding requires version_source kind {CORE_QUALIFIED}: "
            "the revision is the one Core main qualified, never a channel head "
            "or a consumer's choice",
        )


def _check_core_self(binding: Binding, where: str) -> None:
    """A core-self binding: Core's own pins, advanced through the canary.

    It names no file (the engine moves every Core self-pin in Core's workflows
    and re-renders the generated ones), takes the ``core-candidate`` source
    only, and always requires the promotion canary as its proof: the canary is
    the qualification, so a core-self proposal never merges without it. Only
    Core may declare one (``parse``).
    """
    if binding.producer != CORE_REPOSITORY:
        raise _fail(f"{where}.producer", f"a core-self binding names {CORE_REPOSITORY}")
    for name in ("file", "lock", "package", "refresh", "environment", "artifact"):
        if getattr(binding, name) is not None:
            raise _fail(where, f"a core-self binding names no {name}")
    if binding.fields:
        raise _fail(where, "a core-self binding moves uses: pins, not document fields")
    source = binding.version_source
    if source is None or source.kind != CORE_CANDIDATE:
        raise _fail(
            f"{where}.version_source",
            f"a core-self binding requires version_source kind {CORE_CANDIDATE}",
        )
    if binding.proof != CORE_SELF_PROOF or not binding.policy.requires_proof:
        raise _fail(
            where,
            f"a core-self binding requires proof {CORE_SELF_PROOF} and "
            "requires_proof: true; the promotion canary qualifies the candidate",
        )
    if not binding.policy.auto_pr:
        raise _fail(where, "a core-self binding is delivered by pull request only")


def _check_evidence(binding: Binding, where: str) -> None:
    if not binding.evidence:
        return
    if binding.klass != "contract":
        raise _fail(where, "evidence is a key of a contract binding only")
    pinned = {path for entry in binding.fields.values() for path in entry.paths}
    for item in binding.evidence:
        if item.path in pinned:
            raise _fail(
                f"{where}.evidence.{item.path}",
                "is already written by a field; one path has one source",
            )
        if (
            item.source.startswith("file.")
            and item.match is None
            and not binding.artifact
        ):
            raise _fail(
                f"{where}.evidence.{item.path}",
                "a file source needs match, or the binding's artifact",
            )


def _check_class(binding: Binding, where: str) -> None:
    _check_evidence(binding, where)
    source = binding.version_source
    if binding.klass != WORKFLOW_ENV and (binding.env or binding.form is not None):
        raise _fail(where, "env and form are keys of a workflow-env binding only")
    if binding.klass == WORKFLOW_REF:
        _check_workflow_ref(binding, where)
        return
    if binding.call is not None:
        raise _fail(where, "call is a key of a workflow-ref binding only")
    if binding.also:
        raise _fail(where, "also is a key of a workflow-ref binding only")
    if source is not None and source.kind in WORKFLOW_REF_SOURCES:
        raise _fail(
            f"{where}.version_source",
            f"{source.kind} is the version source of a workflow-ref binding only",
        )
    if binding.klass == CORE_SELF:
        _check_core_self(binding, where)
        return
    if source is not None and source.kind == CORE_CANDIDATE:
        raise _fail(
            f"{where}.version_source",
            f"{CORE_CANDIDATE} is the version source of a core-self binding only",
        )
    if binding.klass == CORE_REF:
        _check_core_ref(binding, where)
        return
    if binding.klass == WORKFLOW_ENV:
        _check_workflow_env(binding, where)
        return
    if source is not None and source.kind == CORE_QUALIFIED:
        raise _fail(
            f"{where}.version_source",
            f"{CORE_QUALIFIED} is the version source of a core-ref binding only "
            "(or of a workflow-env binding on Core)",
        )
    if binding.klass == "library":
        for name in ("lock", "package", "refresh"):
            if getattr(binding, name) is None:
                raise _fail(where, f"a library binding requires {name}")
        refresh = binding.refresh or ""
        # The command must name the package it moves. It need not name the
        # version: a consumer that follows a moving tag resolves the version
        # *from* the tag (``uv lock --upgrade-package X`` has no way to accept
        # one), so requiring the token would force every such consumer to wrap
        # the command in a script. What the token was standing in for — that
        # the lock ends up on the release the pull request claims — is checked
        # directly: ``converge`` re-reads the lock after the refresh and blocks
        # unless it pins the resolved version.
        if "{package}" not in refresh:
            raise _fail(f"{where}.refresh", "must name {package}")
        if binding.file or binding.fields or binding.environment:
            raise _fail(where, "a library binding names a lock, not a file or target")
    elif binding.klass == "contract":
        if not binding.file or not binding.fields or not binding.proof:
            raise _fail(where, "a contract binding requires file, fields and proof")
        if binding.environment:
            raise _fail(where, "a contract binding names a file, not a lock or target")
        # A contract pin may have coupled carriers: the JSON document names the
        # release, and a manifest plus lock install it. Splitting them across
        # two pull requests leaves one contradicting the other, so a contract
        # may also declare the library triple. It is all three or none: a lock
        # with no refresh is a pin the engine sees drift on but cannot move.
        coupled = {
            name: getattr(binding, name) for name in ("lock", "package", "refresh")
        }
        missing = sorted(name for name, value in coupled.items() if value is None)
        if missing and len(missing) < len(coupled):
            raise _fail(
                where,
                "a contract binding names a file, not a lock or target, unless it "
                f"declares lock, package and refresh together (missing {missing})",
            )
        if not missing and "{package}" not in (binding.refresh or ""):
            raise _fail(f"{where}.refresh", "must name {package}")
    else:
        if binding.version_source is not None:
            raise _fail(
                f"{where}.version_source",
                "a deployed binding dispatches a release to its environment; it "
                "cannot also follow what is deployed (version_source is for "
                "library and contract bindings)",
            )
        if not binding.environment:
            raise _fail(where, "a deployed binding requires an environment")
        if binding.file or binding.fields or binding.lock:
            raise _fail(where, "a deployed binding dispatches; it writes no file")
    for name, entry in binding.fields.items():
        for path in entry.paths:
            if not _DOTTED.match(path):
                raise _fail(f"{where}.fields.{name}", f"{path!r} is not a dotted path")
    if "digest" in binding.fields and not binding.artifact:
        raise _fail(
            where,
            "a digest field must name which published file it pins (artifact:)",
        )


def parse(
    document: object, source: str = "<memory>", *, isolate: bool = False
) -> Bindings:
    """Parse an ``l9.bindings/v1`` document.

    Strict by default: any error raises. With ``isolate`` (a consumer's own
    file, ``load``), an error confined to one entry of ``bindings`` rejects
    that entry only (``Bindings.rejected``) and the others parse. Everything
    that makes the file itself untrustworthy still raises: not a mapping, an
    unknown top-level key, the wrong schema or consumer, a malformed
    ``defaults``, no binding, or an id declared twice (counting rejected
    entries, so a refused entry cannot hide a duplicate).
    """
    if not isinstance(document, dict):
        raise _fail(source, "must be a mapping")
    unknown = sorted(set(document) - _TOP_KEYS)
    if unknown:
        raise _fail(source, f"names unknown key(s) {unknown}")
    if document.get("schema") != SCHEMA:
        raise _fail(source, f"schema must be {SCHEMA!r}")
    consumer = _string(document.get("consumer"), f"{source}.consumer")
    if not _REPO.match(consumer):
        raise _fail(f"{source}.consumer", "must be owner/name")
    opt_out = _opt_out(document.get("defaults"), f"{source}.defaults")
    # `bindings`, when present, is non-empty; a file that only declines
    # organization defaults may omit it (schema: bindings or defaults).
    raw_bindings = document.get("bindings")
    if raw_bindings is None and opt_out:
        raw_bindings = []
    elif not isinstance(raw_bindings, list) or not raw_bindings:
        raise _fail(source, "must declare at least one binding or opt out of a default")
    parsed: list[Binding] = []
    rejected: list[Rejected] = []
    seen: set[str] = set()
    for position, raw in enumerate(raw_bindings):
        declared_id = _declared(raw, "id")
        if declared_id is not None and not _SLUG.match(declared_id):
            declared_id = None
        if declared_id is not None:
            if declared_id in seen:
                raise _fail(source, f"declares binding {declared_id!r} twice")
            seen.add(declared_id)
        try:
            binding = _binding(raw, position)
        except BindingsInvalid as error:
            if not isolate:
                raise
            label = (
                f"bindings[{declared_id}]"
                if declared_id is not None
                else f"bindings[{position}]"
            )
            rejected.append(
                Rejected(
                    label=label,
                    reason=f"{source}: {error}",
                    id=declared_id,
                    producer=_declared(raw, "producer"),
                )
            )
            continue
        if binding.klass == CORE_SELF and consumer != CORE_REPOSITORY:
            # Not isolated: a consumer naming Core's own pins as its binding
            # is a file that claims authority it does not have.
            raise _fail(
                f"{source}.bindings[{binding.id}]",
                f"only {CORE_REPOSITORY} may declare a core-self binding",
            )
        # A binding that parsed declared a well-formed id, already counted.
        parsed.append(binding)
    return Bindings(
        consumer=consumer,
        bindings=tuple(parsed),
        opt_out=opt_out,
        rejected=tuple(rejected),
    )


def _one_owner_per_job(declared: Bindings, source: str) -> Bindings:
    """Reject every workflow-ref binding whose job another one also names.

    Nothing says which of them owns the pin, so none is acted on.
    """
    owners: dict[tuple[str | None, str], list[str]] = {}
    for binding in declared.bindings:
        for call in binding.calls:
            owners.setdefault((binding.file, call.job), []).append(binding.id)
    refused: dict[str, str] = {}
    for (file, job), identifiers in owners.items():
        if len(identifiers) > 1:
            for identifier in identifiers:
                refused.setdefault(
                    identifier,
                    f"{file} jobs.{job} is named by bindings {identifiers}; one "
                    "binding owns a job's pin, so none of them moves",
                )
    if not refused:
        return declared
    return replace(
        declared,
        bindings=tuple(b for b in declared.bindings if b.id not in refused),
        rejected=declared.rejected
        + tuple(
            Rejected(
                label=f"bindings[{b.id}]",
                reason=f"{source}: bindings[{b.id}]: {refused[b.id]}",
                id=b.id,
                producer=b.producer,
            )
            for b in declared.bindings
            if b.id in refused
        ),
    )


def _declared(raw: object, key: str) -> str | None:
    """A string value an entry declares under ``key``, stripped; else ``None``."""
    if not isinstance(raw, dict):
        return None
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def _opt_out(raw: object, where: str) -> tuple[str, ...]:
    """``defaults.opt_out``: ids of organization defaults this consumer declines."""
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise _fail(where, "must be a mapping")
    unknown = sorted(set(raw) - _DEFAULTS_KEYS)
    if unknown:
        raise _fail(where, f"names unknown key(s) {unknown}")
    ids = raw.get("opt_out")
    if not isinstance(ids, list) or not ids:
        raise _fail(f"{where}.opt_out", "must be a non-empty list of binding ids")
    for identifier in ids:
        if not isinstance(identifier, str) or not _SLUG.match(identifier):
            raise _fail(f"{where}.opt_out", f"{identifier!r} is not a binding id")
    if len(set(ids)) != len(ids):
        raise _fail(f"{where}.opt_out", "names an id twice")
    return tuple(ids)


def load(workspace: pathlib.Path) -> Bindings | None:
    """Read ``.l9/bindings.yaml``; ``None`` when the consumer declares none.

    One invalid binding rejects that binding only (``parse(isolate=True)``);
    a file-level error still raises. Two workflow-ref bindings that name one job
    of one file are both rejected (``_one_owner_per_job``).
    """
    path = workspace / PATH
    if not path.is_file():
        return None
    try:
        document: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise BindingsInvalid(f"{path} is not readable YAML: {error}") from error
    return _one_owner_per_job(parse(document, str(path), isolate=True), str(path))

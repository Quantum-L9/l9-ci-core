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
from dataclasses import dataclass, field
from typing import Any

import yaml

SCHEMA = "l9.bindings/v1"
PATH = pathlib.Path(".l9/bindings.yaml")

CORE_REF = "core-ref"
# A pin written as the value of a workflow ``env:`` key (workflow- or
# job-level): the commit or tag a workflow checks a producer out at
# (tools/l9_bindings/workflow_env.py). Never auto-merged.
WORKFLOW_ENV = "workflow-env"
CLASSES = ("library", "deployed", "contract", CORE_REF, WORKFLOW_ENV)
# The value a workflow-env binding writes: the release's full 40-hex commit, or
# its release tag (vMAJOR.MINOR.PATCH).
FORM_COMMIT = "commit"
FORM_TAG = "tag"
FORMS = (FORM_COMMIT, FORM_TAG)
_ENV_TARGET_KEYS = {"file", "key", "job"}
_ENV_KEY = re.compile(r"^[A-Za-z_]\w*$", re.ASCII)
_JOB_ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_WORKFLOW_FILE = re.compile(r"^\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml$")
# The one producer a core-ref binding may name: it pins Core's own reusable
# workflows and actions in a consumer workflow (tools/l9_bindings/core_ref.py).
CORE_REPOSITORY = "Quantum-L9/l9-ci-core"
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
VERSION_SOURCE_KINDS = (DEPLOYED_READINESS, CORE_QUALIFIED)
_VERSION_SOURCE_KEYS = {"kind", "url", "field", "environment"}
_CORE_QUALIFIED_KEYS = {"kind"}
_ENVIRONMENT = re.compile(r"^[a-z0-9][a-z0-9-]*$")

_SLUG = re.compile(r"^[a-z][a-z0-9-]*$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_CHANNEL = re.compile(r"^v[0-9]+$")
_DOTTED = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$")

#: Core's release plane, read from this engine's own checkout (the list a run
#: obeys is the one reviewed into the engine revision it runs; core_ref.py).
RELEASE_PLANE = (
    pathlib.Path(__file__).resolve().parents[2] / ".l9" / "release-plane.yaml"
)
#: The refusal every core-ref auto_merge receives unless its consumer is an
#: allowlisted auto-merge consumer (MC-A543); the text predates the allowlist.
CORE_REF_AUTO_MERGE_REFUSED = (
    "a core-ref binding is never auto-merged: a Core pin change is "
    "reviewed before use (release-plane safeguard "
    "reviewed_consumer_change_before_use)"
)
_CONSISTENCY_TEST = re.compile(r"^(?!/)(?!.*(?:^|/)\.\.(?:/|$))[A-Za-z0-9_./-]+\.py$")


@dataclass(frozen=True)
class AutoMergeConsumer:
    """A consumer whose core-ref proposal the engine may auto-merge (MC-A543).

    Listed in Core's release plane
    (``core_release.optional_integration_channel.auto_merge_consumers``) by a
    Founder ruling. The engine still enables auto-merge only when one proposal
    moves every core-ref pin of the consumer to the same revision and proves
    them equal (converge.py), and the consumer's own ``consistency_test``, which
    asserts the same equality, exists in its checkout.
    """

    repository: str
    consistency_test: str


def core_ref_auto_merge_consumers(
    plane: pathlib.Path = RELEASE_PLANE,
) -> dict[str, AutoMergeConsumer]:
    """The allowlisted core-ref auto-merge consumers, by repository.

    Fails closed: an unreadable plane, a missing list or a malformed entry
    yields no consumer for that entry, so the auto_merge it would have allowed
    is refused.
    """
    try:
        document: Any = yaml.safe_load(plane.read_text(encoding="utf-8"))
        entries = document["core_release"]["optional_integration_channel"].get(
            "auto_merge_consumers", []
        )
    except (
        OSError,
        UnicodeDecodeError,
        yaml.YAMLError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        return {}
    if not isinstance(entries, list):
        return {}
    allowed: dict[str, AutoMergeConsumer] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        repository = entry.get("repository")
        test = entry.get("consistency_test")
        ruling = entry.get("ruling")
        if (
            isinstance(repository, str)
            and _REPO.match(repository)
            and isinstance(test, str)
            and _CONSISTENCY_TEST.match(test)
            and isinstance(ruling, str)
            and ruling.strip()
        ):
            allowed[repository] = AutoMergeConsumer(repository, test)
    return allowed


class BindingsInvalid(Exception):
    """The declared edge set cannot be trusted, so nothing may act on it."""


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

    @property
    def producer_url(self) -> str:
        return f"https://github.com/{self.producer}.git"


@dataclass(frozen=True)
class Bindings:
    consumer: str
    bindings: tuple[Binding, ...]
    #: Ids of organization-default bindings this consumer declines (defaults.py).
    opt_out: tuple[str, ...] = ()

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
    if kind == CORE_QUALIFIED:
        extra = sorted(set(raw) - _CORE_QUALIFIED_KEYS)
        if extra:
            raise _fail(where, f"a {CORE_QUALIFIED} source takes no key {extra}")
        return VersionSource(kind=kind)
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
    auto_merge = _boolean(raw.get("auto_merge", False), f"{where}.auto_merge")
    requires_proof = _boolean(
        raw.get("requires_proof", klass == "contract"), f"{where}.requires_proof"
    )
    if klass == "contract" and not requires_proof:
        raise _fail(where, "a contract binding always requires its proof")
    if klass == "contract" and auto_merge:
        raise _fail(
            where,
            "a contract binding is never auto-merged: its pin carries prose "
            "invariants a field rewrite cannot regenerate",
        )
    if klass == "deployed" and auto_pr:
        raise _fail(where, "a deployed binding has no pull request; it dispatches")
    # A core-ref auto_merge is judged with its consumer in parse()
    # (_core_ref_auto_merge): only an allowlisted consumer may declare it.
    if klass == WORKFLOW_ENV and auto_merge:
        raise _fail(
            where,
            "a workflow-env binding is never auto-merged: the pin selects the "
            "code a workflow checks out and runs, so its move is reviewed",
        )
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


def _check_class(binding: Binding, where: str) -> None:
    source = binding.version_source
    if binding.klass != WORKFLOW_ENV and (binding.env or binding.form is not None):
        raise _fail(where, "env and form are keys of a workflow-env binding only")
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


def parse(document: object, source: str = "<memory>") -> Bindings:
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
    bindings = tuple(
        _binding(raw, position) for position, raw in enumerate(raw_bindings)
    )
    seen: set[str] = set()
    for binding in bindings:
        if binding.id in seen:
            raise _fail(source, f"declares binding {binding.id!r} twice")
        seen.add(binding.id)
    _core_ref_auto_merge(consumer, bindings, source)
    return Bindings(consumer=consumer, bindings=bindings, opt_out=opt_out)


def _core_ref_auto_merge(
    consumer: str, bindings: tuple[Binding, ...], source: str
) -> None:
    """Refuse a core-ref auto_merge outside the MC-A543 opt-in.

    Only a consumer Core's release plane lists in ``auto_merge_consumers`` may
    declare it, and then on every core-ref binding it declares or on none: a
    split declaration would auto-merge one Core pin while another waits, which
    is the unequal state the consumer's consistency test refuses.
    """
    core_refs = [b for b in bindings if b.klass == CORE_REF]
    merging = [b for b in core_refs if b.policy.auto_merge]
    if not merging:
        return
    if consumer not in core_ref_auto_merge_consumers():
        raise _fail(
            f"{source}.bindings[{merging[0].id}].policy", CORE_REF_AUTO_MERGE_REFUSED
        )
    held = [b.id for b in core_refs if not b.policy.auto_merge]
    if held:
        raise _fail(
            f"{source}.bindings",
            "a core-ref binding is auto-merged only when every core-ref binding "
            f"of the consumer is: {', '.join(b.id for b in merging)} declare "
            f"auto_merge but {', '.join(held)} do not",
        )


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
    """Read ``.l9/bindings.yaml``; ``None`` when the consumer declares none."""
    path = workspace / PATH
    if not path.is_file():
        return None
    try:
        document: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise BindingsInvalid(f"{path} is not readable YAML: {error}") from error
    return parse(document, str(path))

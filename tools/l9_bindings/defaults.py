"""Organization binding defaults: a consumer's bindings derived at the top.

Core's policy (``.l9/binding-defaults.yaml``, schema ``l9.binding-defaults/v1``)
names the edges every consumer should keep current, and this module derives
each consumer's bindings from that policy plus what the consumer's own
checkout shows:

* **core-ref**: one binding per (repository, workflow) pair Core's release
  plane admits for the consumer, when that workflow exists in the checkout.
  The release plane stays the sole admission list (``core_ref.narrowing``
  re-checks every surface), Core qualifies the revision, and a derived
  binding takes the MC-A545 default: its proposal auto-merges once the
  engine's mechanical gate holds (converge.py ``_merge_ready``).
* **library**: one binding per policy library whose package the consumer's
  lock file resolves. A producer never binds to itself.

A consumer's own ``.l9/bindings.yaml`` is optional. When present, a declared
binding replaces the derived one with the same id or for the same edge (the
same core-ref workflow, or the same library producer and package), and
``defaults.opt_out`` declines a derived binding by id. Missing, unreadable or
malformed policy fails closed: no consumer is converged on a guess.
"""

from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass
from typing import Any

import yaml

from . import locks, model
from .model import Binding, Bindings

ROOT = pathlib.Path(__file__).resolve().parents[2]
POLICY = ROOT / ".l9" / "binding-defaults.yaml"
SCHEMA = "l9.binding-defaults/v1"
# workflow_refs is read by workflow_ref.admitted (the edges a workflow-ref
# binding may move); it derives no binding. delivery is read by ``delivery``
# below (how a drifted binding reaches the consumer); it derives no binding.
# private_producers is read by private_producer.pairs (the private producers a
# consumer's bindings may read); it derives no binding either.
_TOP_KEYS = {
    "schema",
    "core_ref",
    "libraries",
    "contracts",
    "workflow_refs",
    "private_producers",
    "vendored",
    "delivery",
    "exceptions",
}
#: The binding classes that write a consumer file, each delivered one way
#: (``delivery``). ``deployed`` dispatches a deployment and writes nothing.
DELIVERY_CLASSES = ("core-ref", "library", "contract", "workflow-ref", "workflow-env")
#: ``direct``: one commit on the consumer's default branch, no pull request.
#: ``pull``: a proposal branch and pull request (the engine's original path).
DELIVERY_MODES = ("direct", "pull")
_CORE_REF_KEYS = {"channel", "id_prefix"}
_LIBRARY_KEYS = {"id", "producer", "channel", "package", "lock", "refresh"}
_CONTRACT_REQUIRED = {"id", "producer", "channel", "file", "fields", "proof"}
_CONTRACT_KEYS = _CONTRACT_REQUIRED | {"artifact"}
_VENDORED_KEYS = {"id", "consumer", "producer", "branch", "paths", "lock", "refresh"}
_VENDORED_ID = re.compile(r"^[a-z][a-z0-9-]*$")
_VENDORED_PATH = re.compile(
    r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*$"
)


class DefaultsInvalid(model.BindingsInvalid):
    """The organization policy cannot be read, so nothing is derived."""


@dataclass(frozen=True)
class Library:
    id: str
    producer: str
    channel: str
    package: str
    lock: str
    refresh: str


@dataclass(frozen=True)
class DefaultsPolicy:
    core_ref_channel: str
    core_ref_prefix: str
    libraries: tuple[Library, ...]
    #: Contract defaults, kept as raw binding mappings: each is validated by the
    #: same closed model as a declared contract binding (``_check``).
    contracts: tuple[dict[str, Any], ...] = ()
    #: Vendored edges by consumer: each names the one repository it applies to.
    vendored: tuple[tuple[str, Binding], ...] = ()


def load_policy(path: pathlib.Path = POLICY) -> DefaultsPolicy:
    """The organization policy; raises ``DefaultsInvalid`` on anything malformed."""
    try:
        document: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise DefaultsInvalid(f"{path} is not readable YAML: {error}") from error
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise DefaultsInvalid(f"{path}: schema must be {SCHEMA!r}")
    unknown = sorted(set(document) - _TOP_KEYS)
    if unknown:
        raise DefaultsInvalid(f"{path}: names unknown key(s) {unknown}")
    core = document.get("core_ref")
    if not isinstance(core, dict) or set(core) != _CORE_REF_KEYS:
        raise DefaultsInvalid(
            f"{path}.core_ref must name exactly {sorted(_CORE_REF_KEYS)}"
        )
    raw_libraries = document.get("libraries")
    if not isinstance(raw_libraries, list):
        raise DefaultsInvalid(f"{path}.libraries must be a list")
    libraries: list[Library] = []
    for position, raw in enumerate(raw_libraries):
        where = f"{path}.libraries[{position}]"
        if not isinstance(raw, dict) or set(raw) != _LIBRARY_KEYS:
            raise DefaultsInvalid(f"{where} must name exactly {sorted(_LIBRARY_KEYS)}")
        if not all(isinstance(raw[key], str) and raw[key] for key in _LIBRARY_KEYS):
            raise DefaultsInvalid(f"{where}: every value must be a non-empty string")
        libraries.append(Library(**{key: raw[key] for key in _LIBRARY_KEYS}))
    contracts = _contracts(document.get("contracts", []), path)
    vendored = _vendored(document.get("vendored", []), path)
    ids = [library.id for library in libraries] + [c["id"] for c in contracts]
    ids += [binding.id for _, binding in vendored]
    if len(set(ids)) != len(ids):
        raise DefaultsInvalid(f"{path}: a default id is listed twice")
    policy = DefaultsPolicy(
        core_ref_channel=str(core["channel"]),
        core_ref_prefix=str(core["id_prefix"]),
        libraries=tuple(libraries),
        contracts=contracts,
        vendored=vendored,
    )
    # Every derived binding must pass the same closed model a declared one does.
    _check(policy, path)
    return policy


def delivery(path: pathlib.Path = POLICY) -> dict[str, str]:
    """How each binding class reaches a consumer: ``direct`` or ``pull``.

    Read from the policy's ``delivery`` mapping, which must name every class in
    ``DELIVERY_CLASSES`` exactly once with a mode in ``DELIVERY_MODES``. An
    absent mapping is the engine's original behaviour (``pull`` for every
    class); a malformed one raises ``DefaultsInvalid``: the engine never guesses
    how to deliver.
    """
    try:
        document: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise DefaultsInvalid(f"{path} is not readable YAML: {error}") from error
    if not isinstance(document, dict):
        raise DefaultsInvalid(f"{path}: the policy is not a mapping")
    raw = document.get("delivery")
    if raw is None:
        return dict.fromkeys(DELIVERY_CLASSES, "pull")
    if not isinstance(raw, dict) or set(raw) != set(DELIVERY_CLASSES):
        raise DefaultsInvalid(
            f"{path}.delivery must name exactly {list(DELIVERY_CLASSES)}"
        )
    for klass, mode in raw.items():
        if mode not in DELIVERY_MODES:
            raise DefaultsInvalid(
                f"{path}.delivery.{klass} is {mode!r}; one of {list(DELIVERY_MODES)}"
            )
    return {str(klass): str(mode) for klass, mode in raw.items()}


#: The kinds of census exception (``exceptions``): a reference Core declines to
#: manage (``unadmitted``) or deliberately holds where it is (``frozen``).
EXCEPTION_KINDS = ("unadmitted", "frozen")
_EXCEPTION_KEYS = {"repository", "file", "kind", "reason", "decided"}
_EXCEPTION_REQUIRED = {"repository", "kind", "reason", "decided"}
_DECIDED = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class Exception_:
    """One reference set the census reports as explained but unmanaged.

    ``file`` absent covers every workflow of the repository. Every entry names
    why and when it was decided, so an exception is never an unexplained pin.
    """

    repository: str
    kind: str
    reason: str
    decided: str
    file: str | None = None

    def covers(self, repository: str, file: str) -> bool:
        return self.repository.lower() == repository.lower() and (
            self.file is None or self.file == file
        )


def exceptions(path: pathlib.Path = POLICY) -> tuple[Exception_, ...]:
    """The policy's ``exceptions`` list; raises ``DefaultsInvalid`` if malformed."""
    try:
        document: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise DefaultsInvalid(f"{path} is not readable YAML: {error}") from error
    raw = document.get("exceptions", []) if isinstance(document, dict) else None
    if not isinstance(raw, list):
        raise DefaultsInvalid(f"{path}.exceptions must be a list")
    found: list[Exception_] = []
    for position, entry in enumerate(raw):
        where = f"{path}.exceptions[{position}]"
        if not isinstance(entry, dict):
            raise DefaultsInvalid(f"{where} must be a mapping")
        keys = set(entry)
        if keys - _EXCEPTION_KEYS or _EXCEPTION_REQUIRED - keys:
            raise DefaultsInvalid(
                f"{where} must name {sorted(_EXCEPTION_REQUIRED)} and may name file"
            )
        if not all(isinstance(entry[key], str) and entry[key] for key in keys):
            raise DefaultsInvalid(f"{where}: every value must be a non-empty string")
        if entry["kind"] not in EXCEPTION_KINDS:
            raise DefaultsInvalid(
                f"{where}.kind must be one of {list(EXCEPTION_KINDS)}"
            )
        if not _DECIDED.match(entry["decided"]):
            raise DefaultsInvalid(f"{where}.decided must be a YYYY-MM-DD date")
        found.append(Exception_(**{key: entry[key] for key in keys}))
    return tuple(found)


def _contracts(raw: object, path: pathlib.Path) -> tuple[dict[str, Any], ...]:
    """Contract defaults: a consumer's JSON pin file the engine rewrites.

    Each entry is a contract binding without a consumer (id, producer, channel,
    file, fields, proof, optional artifact). It is derived only when the
    consumer's checkout has ``file``, and is never auto-merged; its proof is the
    consumer's own verifier.
    """
    if not isinstance(raw, list):
        raise DefaultsInvalid(f"{path}.contracts must be a list")
    contracts: list[dict[str, Any]] = []
    for position, entry in enumerate(raw):
        where = f"{path}.contracts[{position}]"
        if not isinstance(entry, dict):
            raise DefaultsInvalid(f"{where} must be a mapping")
        missing = sorted(_CONTRACT_REQUIRED - set(entry))
        extra = sorted(set(entry) - _CONTRACT_KEYS)
        if missing or extra:
            raise DefaultsInvalid(
                f"{where} must name {sorted(_CONTRACT_REQUIRED)} (and optionally "
                f"artifact); missing {missing}, unknown {extra}"
            )
        contracts.append(dict(entry))
    return tuple(contracts)


def _vendored(raw: object, path: pathlib.Path) -> tuple[tuple[str, Binding], ...]:
    """Vendored edges: files ``consumer`` commits as a copy of ``producer``'s.

    Only this policy declares the class (``vendored.py``), so the entry is the
    admission. It always reaches its consumer as a pull request and merges when
    its CI is green: it changes source code.
    """
    if not isinstance(raw, list):
        raise DefaultsInvalid(f"{path}.vendored must be a list")
    found: list[tuple[str, Binding]] = []
    for position, entry in enumerate(raw):
        where = f"{path}.vendored[{position}]"
        if not isinstance(entry, dict) or set(entry) != _VENDORED_KEYS:
            raise DefaultsInvalid(f"{where} must name exactly {sorted(_VENDORED_KEYS)}")
        texts = {key: value for key, value in entry.items() if key != "paths"}
        if not all(isinstance(value, str) and value for value in texts.values()):
            raise DefaultsInvalid(f"{where}: every value must be a non-empty string")
        paths = entry["paths"]
        if (
            not isinstance(paths, list)
            or not paths
            or not all(isinstance(p, str) and _VENDORED_PATH.match(p) for p in paths)
        ):
            raise DefaultsInvalid(f"{where}.paths must list repository-relative paths")
        if any(
            a == b or b.startswith(f"{a}/")
            for i, a in enumerate(paths)
            for j, b in enumerate(paths)
            if i != j
        ):
            raise DefaultsInvalid(f"{where}.paths names a path twice")
        if not _VENDORED_ID.match(entry["id"]):
            raise DefaultsInvalid(f"{where}.id must match {_VENDORED_ID.pattern}")
        for key in ("consumer", "producer"):
            if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", entry[key]):
                raise DefaultsInvalid(f"{where}.{key} must be owner/name")
        if entry["consumer"].lower() == entry["producer"].lower():
            raise DefaultsInvalid(f"{where}: a repository cannot copy from itself")
        binding = Binding(
            id=entry["id"],
            producer=entry["producer"],
            channel=entry["branch"],
            klass=model.VENDORED,
            policy=model.Policy(auto_pr=True, auto_merge=True, requires_proof=False),
            description=(
                f"Organization default: a copy of {entry['producer']} source."
            ),
            lock=entry["lock"],
            refresh=entry["refresh"],
            version_source=model.VersionSource(
                kind=model.PRODUCER_HEAD, branch=entry["branch"]
            ),
            paths=tuple(paths),
        )
        found.append((entry["consumer"], binding))
    return tuple(found)


def _contract_raw(contract: dict[str, Any]) -> dict[str, Any]:
    return {
        **contract,
        "description": (
            f"Organization default: {contract['file']} pins {contract['producer']}."
        ),
        "class": "contract",
        "policy": {"auto_merge": False, "requires_proof": True},
    }


def _check(policy: DefaultsPolicy, path: pathlib.Path) -> None:
    sample = [_core_ref_raw(policy, ".github/workflows/sample.yml")]
    sample += [_library_raw(library) for library in policy.libraries]
    sample += [_contract_raw(contract) for contract in policy.contracts]
    try:
        model.parse(
            {
                "schema": model.SCHEMA,
                "consumer": "Quantum-L9/sample",
                "bindings": sample,
            }
        )
    except model.BindingsInvalid as error:
        raise DefaultsInvalid(f"{path} derives an invalid binding: {error}") from error


def _core_ref_raw(policy: DefaultsPolicy, workflow: str) -> dict[str, Any]:
    stem = (
        pathlib.PurePosixPath(workflow).stem.lower().replace("_", "-").replace(".", "-")
    )
    return {
        "id": f"{policy.core_ref_prefix}-{stem}",
        "description": f"Organization default: Core pins in {workflow}.",
        "producer": model.CORE_REPOSITORY,
        "channel": policy.core_ref_channel,
        "class": model.CORE_REF,
        "file": workflow,
        "version_source": {"kind": model.CORE_QUALIFIED},
        # No policy: the MC-A545 default (auto-merge, mechanically gated).
    }


def _library_raw(library: Library) -> dict[str, Any]:
    return {
        "id": library.id,
        "description": f"Organization default: {library.package} from {library.producer}.",
        "producer": library.producer,
        "channel": library.channel,
        "class": "library",
        "lock": library.lock,
        "package": library.package,
        "refresh": library.refresh,
        # No policy: the MC-A545 default (auto-merge, mechanically gated).
    }


def release_plane_workflows(
    consumer: str, plane: pathlib.Path | None = None
) -> tuple[str, ...]:
    """The workflows Core's release plane admits for ``consumer``, in order."""
    from . import core_ref

    path = plane or core_ref.RELEASE_PLANE
    try:
        document: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        consumers = document["core_release"]["optional_integration_channel"][
            "consumers"
        ]
        callers = document["consumer_release_engine"].get("engine_callers", [])
    except (OSError, UnicodeDecodeError, yaml.YAMLError, KeyError, TypeError) as error:
        raise DefaultsInvalid(
            f"{path} names no readable consumer list: {error}"
        ) from error
    if not isinstance(consumers, list) or not isinstance(callers, list):
        raise DefaultsInvalid(f"{path}: consumer lists must be lists")
    seen: list[str] = []
    for entry in [*consumers, *callers]:
        if (
            isinstance(entry, dict)
            and entry.get("repository") == consumer
            and isinstance(entry.get("workflow"), str)
            and entry["workflow"] not in seen
        ):
            seen.append(entry["workflow"])
    return tuple(seen)


def release_plane_repositories(plane: pathlib.Path | None = None) -> tuple[str, ...]:
    """Every repository the release plane names, for discovery."""
    from . import core_ref

    path = plane or core_ref.RELEASE_PLANE
    try:
        document: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        entries = [
            *document["core_release"]["optional_integration_channel"]["consumers"],
            *document["consumer_release_engine"].get("engine_callers", []),
        ]
    except (OSError, UnicodeDecodeError, yaml.YAMLError, KeyError, TypeError) as error:
        raise DefaultsInvalid(
            f"{path} names no readable consumer list: {error}"
        ) from error
    found: list[str] = []
    for entry in entries:
        repository = entry.get("repository") if isinstance(entry, dict) else None
        if isinstance(repository, str) and repository not in found:
            found.append(repository)
    return tuple(found)


def _standard_release(
    consumer: str, workspace: pathlib.Path, plane: pathlib.Path | None
) -> tuple[str, ...]:
    """The workflows of ``consumer`` a standing rule admits and that fit it.

    A listed pair is derived from its entry, so it is never derived twice.
    """
    from . import core_ref, standard_release

    try:
        listed = release_plane_workflows(consumer, plane)
        excepted = exceptions()
        found = []
        for rule in standard_release.load_all(plane):
            path = workspace / rule.workflow
            if (
                rule.workflow not in listed
                and rule.covers(consumer, rule.workflow, excepted)
                and not path.is_symlink()
                and path.is_file()
                and rule.fits(path.read_text(encoding="utf-8"))
            ):
                found.append(rule.workflow)
        return tuple(found)
    except (core_ref.CoreRefError, OSError, UnicodeDecodeError) as error:
        raise DefaultsInvalid(
            f"{consumer}: the standing admission cannot be judged: {error}"
        ) from error


def derive(
    consumer: str,
    workspace: pathlib.Path,
    policy: DefaultsPolicy | None = None,
    plane: pathlib.Path | None = None,
) -> tuple[Binding, ...]:
    """The bindings the policy derives for ``consumer`` from its checkout."""
    policy = policy or load_policy()
    raw: list[dict[str, Any]] = []
    for workflow in release_plane_workflows(consumer, plane):
        if (workspace / workflow).is_file():
            raw.append(_core_ref_raw(policy, workflow))
    for workflow in _standard_release(consumer, workspace, plane):
        raw.append(_core_ref_raw(policy, workflow))
    for library in policy.libraries:
        if library.producer == consumer:
            continue
        if not (workspace / library.lock).is_file():
            continue
        try:
            pin = locks.pinned(workspace, library.lock, library.package)
        except locks.LockUnreadable as error:
            raise DefaultsInvalid(
                f"{consumer} {library.lock} cannot be read for {library.package}: {error}"
            ) from error
        if pin is not None:
            raw.append(_library_raw(library))
    for contract in policy.contracts:
        if contract["producer"] == consumer:
            continue
        if (workspace / str(contract["file"])).is_file():
            raw.append(_contract_raw(contract))
    copies = tuple(
        binding for name, binding in policy.vendored if name.lower() == consumer.lower()
    )
    if not raw:
        return copies
    return (
        *model.parse(
            {"schema": model.SCHEMA, "consumer": consumer, "bindings": raw},
            f"{consumer} (organization defaults)",
        ).bindings,
        *copies,
    )


def _edge(binding: Binding) -> tuple[str, str, str]:
    """What a binding moves: (kind, producer, target). Core's producer is fixed,
    so a core-ref edge is its workflow. A binding that names a locked package
    moves that package, whatever its class: a declared contract coupled to
    ``lock``/``package`` (Cursor-Governance's ``memory``) takes the same edge as
    the library default for that package, so the default is not added beside it
    as a second writer of the same lock entry. Otherwise the edge is the file."""
    if binding.klass == model.CORE_REF:
        return (model.CORE_REF, model.CORE_REPOSITORY, str(binding.file))
    if binding.klass == model.WORKFLOW_ENV:
        # A workflow-env binding names no file; what it moves is its env keys.
        return (
            model.WORKFLOW_ENV,
            binding.producer,
            ",".join(sorted(target.label for target in binding.env)),
        )
    if binding.klass == model.VENDORED:
        return (model.VENDORED, binding.producer, ",".join(binding.paths))
    if binding.package:
        return ("package", binding.producer, binding.package)
    return (binding.klass, binding.producer, str(binding.file))


def resolve(
    consumer: str | None,
    workspace: pathlib.Path,
    policy: DefaultsPolicy | None = None,
    plane: pathlib.Path | None = None,
) -> Bindings | None:
    """Declared bindings merged over derived ones; ``None`` when there are none.

    The consumer name comes from the declared file when there is one, else from
    the caller (the converge job's matrix entry). A declared binding wins over a
    derived one with the same id or the same edge; ``defaults.opt_out`` drops a
    derived one by id. An id that is opted out and also declared is invalid.
    """
    declared = model.load(workspace)
    if declared is not None and consumer is not None and declared.consumer != consumer:
        raise model.BindingsInvalid(
            f"{model.PATH} names consumer {declared.consumer}, not {consumer}"
        )
    name = declared.consumer if declared is not None else consumer
    if name is None:
        return None
    derived = derive(name, workspace, policy, plane)
    explicit = declared.bindings if declared is not None else ()
    opt_out = declared.opt_out if declared is not None else ()
    clash = sorted(set(opt_out) & {binding.id for binding in explicit})
    if clash:
        raise model.BindingsInvalid(
            f"{model.PATH} both declares and opts out of {clash}"
        )
    rejected = list(declared.rejected) if declared is not None else []
    clash = sorted(set(opt_out) & {entry.id for entry in rejected if entry.id})
    if clash:
        raise model.BindingsInvalid(
            f"{model.PATH} both declares and opts out of {clash}"
        )
    taken_ids = {binding.id for binding in explicit}
    taken_edges = {_edge(binding) for binding in explicit}
    kept = [
        binding
        for binding in derived
        if binding.id not in taken_ids
        and binding.id not in opt_out
        and _edge(binding) not in taken_edges
    ]
    # A rejected declared binding may have been written to override a default
    # (same id, or the same edge, which cannot be read from an entry the schema
    # refused). Converging the default in its place would move what the
    # consumer declared it moves differently, so every default it may shadow —
    # same id or same producer — is held and reported, never substituted.
    kept, held = _hold_shadowed(kept, rejected)
    rejected.extend(held)
    merged = (*explicit, *kept)
    if not merged and not rejected:
        return None
    return Bindings(
        consumer=name, bindings=merged, opt_out=opt_out, rejected=tuple(rejected)
    )


def _hold_shadowed(
    derived: list[Binding], rejected: list[model.Rejected]
) -> tuple[list[Binding], list[model.Rejected]]:
    """Split ``derived`` into the defaults that still converge and those held
    because a rejected declared binding may override them (BINDING-ISOLATE)."""
    if not rejected:
        return derived, []
    kept: list[Binding] = []
    held: list[model.Rejected] = []
    for binding in derived:
        cause = next(
            (
                entry
                for entry in rejected
                if (entry.id is not None and entry.id == binding.id)
                or (
                    entry.producer is not None
                    and entry.producer.lower() == binding.producer.lower()
                )
            ),
            None,
        )
        if cause is None:
            kept.append(binding)
            continue
        held.append(
            model.Rejected(
                label=f"bindings[{binding.id}]",
                reason=(
                    f"organization default {binding.id!r} is held: declared "
                    f"{cause.label} may override it and is invalid"
                ),
                id=binding.id,
                producer=binding.producer,
            )
        )
    return kept, held

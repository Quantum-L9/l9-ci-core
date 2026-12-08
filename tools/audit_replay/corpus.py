"""The versioned corpus manifest: confirmed audit findings with coordinates."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

SCHEMA = "l9.audit-replay-corpus.v1"
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class CorpusError(ValueError):
    """The manifest is malformed; the replay refuses it rather than guess."""


@dataclass(frozen=True)
class Witness:
    """The executable criterion that fails on the audited head."""

    files: tuple[tuple[str, str], ...]
    tests: tuple[str, ...]
    commit: str | None


@dataclass(frozen=True)
class Finding:
    id: str
    title: str
    subject_paths: tuple[str, ...]
    match_terms: tuple[str, ...]
    witness: Witness | None
    ci_detected: bool
    ci_evidence: str
    repair_commits: tuple[str, ...]
    downstream_repair: str | None

    @property
    def scorable(self) -> bool:
        """Only a finding with an executable witness can be matched."""
        return self.witness is not None


@dataclass(frozen=True)
class Case:
    id: str
    repository: str
    pr: int
    base_sha: str
    audited_head: str
    verdict_url: str
    ci_wall_seconds: int | None
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class Corpus:
    version: str
    selection_rule: str
    cases: tuple[Case, ...]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise CorpusError(message)


def _str(obj: dict[str, object], key: str, where: str) -> str:
    value = obj.get(key)
    _require(isinstance(value, str) and bool(value), f"{where}: {key} missing")
    assert isinstance(value, str)
    return value


def _strs(obj: dict[str, object], key: str, where: str) -> tuple[str, ...]:
    value = obj.get(key, [])
    _require(
        isinstance(value, list) and all(isinstance(v, str) and v for v in value),
        f"{where}: {key} must be a list of strings",
    )
    assert isinstance(value, list)
    return tuple(value)


def _sha(value: object, where: str) -> str:
    _require(
        isinstance(value, str) and bool(FULL_SHA.match(value)),
        f"{where}: not a full 40-hex commit sha",
    )
    assert isinstance(value, str)
    return value


def _witness(raw: object, where: str) -> Witness | None:
    if raw is None:
        return None
    _require(isinstance(raw, dict), f"{where}: witness must be an object or null")
    assert isinstance(raw, dict)
    files = raw.get("files")
    _require(isinstance(files, list) and bool(files), f"{where}: witness files empty")
    assert isinstance(files, list)
    pinned = []
    for item in files:
        _require(isinstance(item, dict), f"{where}: witness file must be an object")
        assert isinstance(item, dict)
        digest = item.get("sha256")
        _require(
            isinstance(digest, str) and bool(SHA256.match(digest)),
            f"{where}: witness sha256 must be 64 hex",
        )
        assert isinstance(digest, str)
        pinned.append((_str(item, "path", where), digest))
    commit = raw.get("commit")
    tests = _strs(raw, "tests", where)
    _require(bool(tests), f"{where}: witness names no test")
    return Witness(
        files=tuple(pinned),
        tests=tests,
        commit=None if commit is None else _sha(commit, f"{where} witness"),
    )


def _finding(raw: object, where: str) -> Finding:
    _require(isinstance(raw, dict), f"{where}: finding must be an object")
    assert isinstance(raw, dict)
    fid = _str(raw, "id", where)
    where = f"{where} {fid}"
    detected = raw.get("ci_detected")
    _require(isinstance(detected, bool), f"{where}: ci_detected must be boolean")
    assert isinstance(detected, bool)
    terms = tuple(term.lower() for term in _strs(raw, "match_terms", where))
    _require(bool(terms), f"{where}: match_terms empty")
    paths = _strs(raw, "subject_paths", where)
    _require(bool(paths), f"{where}: subject_paths empty")
    downstream = raw.get("downstream_repair")
    _require(
        downstream is None or isinstance(downstream, str),
        f"{where}: downstream_repair must be a string or null",
    )
    assert downstream is None or isinstance(downstream, str)
    return Finding(
        id=fid,
        title=_str(raw, "title", where),
        subject_paths=paths,
        match_terms=terms,
        witness=_witness(raw.get("witness"), where),
        ci_detected=detected,
        ci_evidence=_str(raw, "ci_evidence", where),
        repair_commits=tuple(
            _sha(c, where) for c in _strs(raw, "repair_commits", where)
        ),
        downstream_repair=downstream,
    )


def _case(raw: object) -> Case:
    _require(isinstance(raw, dict), "case must be an object")
    assert isinstance(raw, dict)
    cid = _str(raw, "id", "case")
    repository = _str(raw, "repository", cid)
    _require(bool(REPOSITORY.match(repository)), f"{cid}: bad repository")
    pr = raw.get("pr")
    _require(isinstance(pr, int) and pr > 0, f"{cid}: pr must be a positive int")
    assert isinstance(pr, int)
    wall = raw.get("ci_wall_seconds")
    _require(
        wall is None or (isinstance(wall, int) and wall >= 0),
        f"{cid}: ci_wall_seconds must be a non-negative int or null",
    )
    assert wall is None or isinstance(wall, int)
    findings = raw.get("findings")
    _require(isinstance(findings, list) and bool(findings), f"{cid}: no findings")
    assert isinstance(findings, list)
    parsed = tuple(_finding(f, cid) for f in findings)
    ids = [f.id for f in parsed]
    _require(len(ids) == len(set(ids)), f"{cid}: duplicate finding id")
    return Case(
        id=cid,
        repository=repository,
        pr=pr,
        base_sha=_sha(raw.get("base_sha"), f"{cid} base_sha"),
        audited_head=_sha(raw.get("audited_head"), f"{cid} audited_head"),
        verdict_url=_str(raw, "verdict_url", cid),
        ci_wall_seconds=wall,
        findings=parsed,
    )


def parse(document: object) -> Corpus:
    _require(isinstance(document, dict), "manifest must be a JSON object")
    assert isinstance(document, dict)
    _require(document.get("schema") == SCHEMA, f"manifest schema must be {SCHEMA}")
    cases = document.get("cases")
    _require(isinstance(cases, list) and bool(cases), "manifest has no cases")
    assert isinstance(cases, list)
    parsed = tuple(_case(c) for c in cases)
    ids = [c.id for c in parsed]
    _require(len(ids) == len(set(ids)), "duplicate case id")
    return Corpus(
        version=_str(document, "version", "manifest"),
        selection_rule=_str(document, "selection_rule", "manifest"),
        cases=parsed,
    )


CORE = Path(__file__).resolve().parents[2]


def confined(path: Path) -> Path:
    """``path`` resolved, refused unless it lies under an allowed directory.

    As in ``tools/pr_class_replay.py``: a CLI path must resolve inside Core's
    checkout, the working directory, the runner's temp directory or the system
    temp directory. A path that escapes them is refused, never followed.
    """
    resolved = Path(os.path.realpath(path))
    roots = [CORE, Path.cwd(), Path(tempfile.gettempdir())]
    runner_temp = os.environ.get("RUNNER_TEMP", "")
    if runner_temp:
        roots.append(Path(runner_temp))
    for root in roots:
        base = Path(os.path.realpath(root))
        if resolved == base or resolved.is_relative_to(base):
            return resolved
    raise CorpusError(f"{path} is outside Core, the working and temp directories")


def load(path: Path) -> Corpus:
    try:
        document = json.loads(confined(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CorpusError(f"{path}: {error}") from error
    return parse(document)

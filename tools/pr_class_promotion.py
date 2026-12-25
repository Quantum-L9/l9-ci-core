#!/usr/bin/env python3
"""Promotion readiness for CI-CLASS: may a repository leave ``shadow``? (CI-LAT-4)

CI-CLASS spec section 8 lets a repository move from ``mode: shadow`` to
``mode: on`` only on evidence. This tool reads that evidence and prints one
verdict, ``PROMOTE`` or ``HOLD``, with every criterion it judged:

``shadow_mode``
    The repository's entry in ``.l9/pr-classes.json`` is ``shadow`` now.
``evidence_present``
    A shadow-mismatch snapshot (the count issue's ``l9-shadow-snapshot``,
    ``tools/shadow_mismatch.py``) was given and parses.
``evidence_fresh``
    The snapshot was scanned at most ``FRESH_HOURS`` before the evaluation,
    and not after it.
``shadow_window``
    At least ``EXIT_HOURS`` between the first and last counted docs-classed run.
``clean_docs_prs``
    At least ``EXIT_DOCS`` distinct clean docs-classed pull requests. Both are 0
    since the founder lifted them (2026-12-25), so a repository with no recorded
    docs-classed run has nothing against it.
``zero_mismatches`` / ``zero_unknowns``
    No mismatch and no unknown run, ever. An unknown blocks like a mismatch.
``kill_switch``
    ``kill_switch`` is a boolean, it is off, and setting it turns this
    repository back to full (``pr_class.resolve_policy``).
``rollback_documented``
    The spec documents the kill switch and the per-repository rollback
    (section 8a).
``fail_closed_fallback``
    A malformed configuration classes this repository ``code``, never lean,
    even with its mode ``on`` (``pr_class.classify``).

The thresholds and the windowing are the counter's own (``EXIT_DOCS``,
``EXIT_HOURS``, ``tally``), so the two cannot drift. ``HOLD`` is the default:
missing, malformed or stale evidence holds, and so does any single failed
criterion.

The verdict is also the gate on a mode flip. ``check_promotions`` refuses a
configuration in which a repository is ``on`` unless
``.l9/pr-class-promotions/<owner>/<name>.json`` holds a receipt that:

* names that repository and records the entry exactly as it is now, except
  ``mode`` (shadow then, ``on`` now);
* carries the shadow-mismatch snapshot it was judged on;
* re-evaluates to ``PROMOTE`` from that snapshot, at its own evaluation time.

The receipt is written by ``evaluate --record`` and committed with the flip;
``tests/tools/test_pr_class_promotion.py`` runs the gate over Core's shipped
configuration on every pull request.

    python3 tools/pr_class_promotion.py evaluate --repository <owner/name> \\
        --evidence <issue body or snapshot JSON> [--now <UTC>] [--record]
    python3 tools/pr_class_promotion.py check

``evaluate`` exits 0 on PROMOTE and 1 on HOLD; ``check`` exits 0 when every
``on`` repository is backed by a valid receipt and 1 otherwise. The tool
changes no mode.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import pr_class  # noqa: E402
import shadow_mismatch  # noqa: E402

ROOT = TOOLS.parent
CONFIG = ROOT / ".l9" / "pr-classes.json"
RECEIPTS = ROOT / ".l9" / "pr-class-promotions"
SPEC = ROOT / "docs" / "campaigns" / "ci-core-analyze-01" / "lanes" / "CI-CLASS-spec.md"
RECEIPT_SCHEMA = "l9.pr-class-promotion/v1"
REPOSITORY_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
PROMOTE = "PROMOTE"
HOLD = "HOLD"
#: The counter scans every 6 hours; a snapshot older than this is stale.
FRESH_HOURS = 24
UTC_FORMAT = shadow_mismatch.UTC_FORMAT
#: What section 8a must say for the rollback to count as documented.
ROLLBACK_MARKERS = (
    "### 8a. Kill switch",
    '`"kill_switch": true`',
    "setting its `mode` to `off`",
)
CRITERIA = (
    "shadow_mode",
    "evidence_present",
    "evidence_fresh",
    "shadow_window",
    "clean_docs_prs",
    "zero_mismatches",
    "zero_unknowns",
    "kill_switch",
    "rollback_documented",
    "fail_closed_fallback",
)


class PromotionError(Exception):
    """A receipt or input that cannot be judged."""


@dataclass
class Criterion:
    name: str
    ok: bool
    evidence: str


@dataclass
class Readiness:
    repository: str
    evaluated_at: str
    criteria: list[Criterion] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        names = [c.name for c in self.criteria]
        if names != list(CRITERIA):
            return HOLD
        return PROMOTE if all(c.ok for c in self.criteria) else HOLD

    def failed(self) -> list[str]:
        return [c.name for c in self.criteria if not c.ok]

    def lines(self) -> list[str]:
        out = [
            f"CI-CLASS promotion readiness: {self.repository} at {self.evaluated_at}"
        ]
        for c in self.criteria:
            out.append(f"  [{'ok' if c.ok else 'FAIL'}] {c.name}: {c.evidence}")
        out.append(f"VERDICT: {self.verdict}")
        return out


def _utc(stamp: str) -> datetime:
    return datetime.strptime(stamp, UTC_FORMAT).replace(tzinfo=timezone.utc)


def read_evidence(text: str | None) -> dict[str, Any] | None:
    """The snapshot in ``text``: an issue body, or the snapshot JSON itself.

    Read only through ``shadow_mismatch.snapshot_of``. ``None`` when there is
    no text, no snapshot, or one in a superseded schema (no current evidence).
    A snapshot that is there but malformed raises ``PromotionError``.
    """

    if not text or not text.strip():
        return None
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict) and "schema" in data:
        text = f"<!-- l9-shadow-snapshot {json.dumps(data)} -->"
    try:
        # Only the counter reads its snapshot: its storage may change
        # (CI-LAT-6-SHADOW); its verdict rules and counts do not. A superseded
        # schema reads as None, i.e. no current evidence.
        return shadow_mismatch.snapshot_of(text)
    except shadow_mismatch.CounterError as error:
        raise PromotionError(f"shadow-mismatch evidence: {error}") from None


def _entry(config: Mapping[str, Any], repository: str) -> tuple[str, Any] | None:
    repositories = config.get("repositories")
    if not isinstance(repositories, dict):
        return None
    for key, entry in repositories.items():
        if key.lower() == repository.lower():
            return key, entry
    return None


def _kill_switch(config: Mapping[str, Any], repository: str) -> Criterion:
    value = config.get("kill_switch")
    if not isinstance(value, bool):
        return Criterion(
            "kill_switch", False, "kill_switch is missing or not a boolean"
        )
    if value:
        return Criterion(
            "kill_switch", False, "kill_switch is on: every repository is full"
        )
    forced = copy.deepcopy(dict(config))
    forced["kill_switch"] = True
    try:
        policy, why = pr_class.resolve_policy(forced, repository)
    except pr_class.ClassError as error:
        return Criterion(
            "kill_switch", False, f"cannot resolve the forced policy: {error}"
        )
    if policy.mode != "off":
        return Criterion("kill_switch", False, f"kill switch left mode={policy.mode}")
    return Criterion(
        "kill_switch", True, f"present and off; when set: mode=off ({why})"
    )


def _rollback(spec_text: str | None) -> Criterion:
    if spec_text is None:
        return Criterion("rollback_documented", False, f"{SPEC.name} is unreadable")
    missing = [m for m in ROLLBACK_MARKERS if m not in spec_text]
    if missing:
        return Criterion("rollback_documented", False, f"section 8a lacks {missing}")
    return Criterion(
        "rollback_documented",
        True,
        "spec 8a: kill switch for every repository, mode off for one",
    )


def _fail_closed(config: Mapping[str, Any], repository: str) -> Criterion:
    found = _entry(config, repository)
    entry = dict(found[1]) if found and isinstance(found[1], dict) else {}
    broken = {
        "schema": pr_class.SCHEMA,
        "kill_switch": False,
        "repositories": {repository: {**entry, "mode": "on", "unknown_key": True}},
    }
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "pr-classes.json"
        path.write_text(json.dumps(broken), encoding="utf-8")
        result = pr_class.classify(
            Path(scratch), path, repository, "pull_request", "0" * 40, "0" * 40
        )
    if result.pr_class != "code" or result.lean or result.codeql != "full":
        return Criterion(
            "fail_closed_fallback",
            False,
            f"malformed config gave class={result.pr_class} lean={result.lean} "
            f"codeql={result.codeql}",
        )
    return Criterion(
        "fail_closed_fallback",
        True,
        f"malformed config, mode on: class=code lean=false codeql=full ({result.reason})",
    )


EVIDENCE_COUNTS = (
    "shadow_window",
    "clean_docs_prs",
    "zero_mismatches",
    "zero_unknowns",
)


def _freshness(snapshot: Mapping[str, Any], now: str) -> Criterion:
    scanned = str(snapshot.get("scanned") or "")
    try:
        age = (_utc(now) - _utc(scanned)).total_seconds() / 3600
    except ValueError:
        return Criterion(
            "evidence_fresh", False, f"scanned {scanned!r} is not a UTC time"
        )
    return Criterion(
        "evidence_fresh",
        0 <= age <= FRESH_HOURS,
        f"scanned {scanned}, {age:.1f} h before evaluation (limit {FRESH_HOURS} h)",
    )


def _count_criteria(counts: Mapping[str, Any]) -> list[Criterion]:
    hours = float(counts["hours"])
    prs = int(counts["docs_prs"])
    return [
        Criterion(
            "shadow_window",
            hours >= shadow_mismatch.EXIT_HOURS,
            f"{hours} h from {counts['first'] or '-'} to {counts['last'] or '-'} "
            f"(need {shadow_mismatch.EXIT_HOURS} h)",
        ),
        Criterion(
            "clean_docs_prs",
            prs >= shadow_mismatch.EXIT_DOCS,
            f"{prs} distinct clean docs PRs (need {shadow_mismatch.EXIT_DOCS})",
        ),
        Criterion(
            "zero_mismatches",
            counts["mismatch"] == 0,
            f"{counts['mismatch']} mismatches",
        ),
        Criterion(
            "zero_unknowns", counts["unknown"] == 0, f"{counts['unknown']} unknowns"
        ),
    ]


def _evidence_criteria(
    snapshot: Mapping[str, Any] | None, repository: str, now: str, note: str
) -> list[Criterion]:
    """The six criteria judged from the shadow-mismatch snapshot."""

    if snapshot is None:
        return [Criterion("evidence_present", False, note)] + [
            Criterion(name, False, "evidence missing")
            for name in ("evidence_fresh", *EVIDENCE_COUNTS)
        ]
    found = [
        Criterion("evidence_present", True, f"snapshot {snapshot.get('schema')}"),
        _freshness(snapshot, now),
    ]
    counts = shadow_mismatch.tally(
        snapshot.get("runs") or [], snapshot.get("folded") or {}
    ).get(_entry_key(snapshot, repository))
    if counts is None and not (shadow_mismatch.EXIT_DOCS or shadow_mismatch.EXIT_HOURS):
        counts = {"hours": 0.0, "docs_prs": 0, "first": "", "last": ""}
        counts |= {"mismatch": 0, "unknown": 0}
    if counts is None:
        return found + [
            Criterion(name, False, "no recorded run for this repository")
            for name in EVIDENCE_COUNTS
        ]
    return found + _count_criteria(counts)


def evaluate(
    repository: str,
    config: Mapping[str, Any],
    snapshot: Mapping[str, Any] | None,
    now: str,
    spec_text: str | None,
    evidence_note: str = "no shadow-mismatch snapshot given",
) -> Readiness:
    """Judge every criterion; the verdict is PROMOTE only when all hold."""

    verdict = Readiness(repository=repository, evaluated_at=now)
    add = verdict.criteria.append

    found = _entry(config, repository)
    mode = found[1].get("mode") if found and isinstance(found[1], dict) else None
    add(Criterion("shadow_mode", mode == "shadow", f"mode={mode or 'not listed'}"))

    verdict.criteria.extend(
        _evidence_criteria(snapshot, repository, now, evidence_note)
    )

    add(_kill_switch(config, repository))
    add(_rollback(spec_text))
    add(_fail_closed(config, repository))
    return verdict


def _entry_key(snapshot: Mapping[str, Any], repository: str) -> str:
    """The snapshot's spelling of ``repository`` (records keep GitHub's case)."""

    names = {str(r.get("repository")) for r in snapshot.get("runs") or []}
    names |= set((snapshot.get("folded") or {}).keys())
    for name in names:
        if name.lower() == repository.lower():
            return name
    return repository


def _digest(value: Any) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def receipt(
    verdict: Readiness, config: Mapping[str, Any], snapshot: Mapping[str, Any]
) -> dict[str, Any]:
    """The record a mode flip is committed with."""

    found = _entry(config, verdict.repository)
    entry = dict(found[1]) if found else {}
    return {
        "schema": RECEIPT_SCHEMA,
        "repository": verdict.repository,
        "evaluated_at": verdict.evaluated_at,
        "verdict": verdict.verdict,
        "criteria": [c.__dict__ for c in verdict.criteria],
        "entry": entry,
        "entry_digest": _digest(entry),
        "snapshot": dict(snapshot),
        "snapshot_digest": _digest(dict(snapshot)),
    }


def receipt_path(repository: str, receipts: Path = RECEIPTS) -> Path:
    owner, name = _repository(repository).split("/", 1)
    # A component that is "." or ".." would leave the receipts directory, and
    # GitHub issues no owner that starts with a dot. A repository name may:
    # Quantum-L9/.github is real, and its receipt is .github.json inside the
    # owner's directory, which escapes nothing.
    if name in (".", "..") or owner.startswith("."):
        raise PromotionError(f"repository {repository!r} is not owner/name")
    return receipts / owner / f"{name}.json"


def check_promotions(
    config: Mapping[str, Any],
    receipts: Path = RECEIPTS,
    spec_text: str | None = None,
) -> list[str]:
    """Every refusal: one line per ``on`` repository a valid receipt does not back."""

    if spec_text is None and SPEC.is_file():
        spec_text = SPEC.read_text(encoding="utf-8")
    refusals: list[str] = []
    repositories = config.get("repositories")
    if not isinstance(repositories, dict):
        return ["the configuration has no repositories object"]
    for repository, entry in sorted(repositories.items()):
        if not isinstance(entry, dict) or entry.get("mode") != "on":
            continue
        problem = _refusal(repository, entry, config, receipts, spec_text)
        if problem:
            refusals.append(f"{repository}: mode on refused: {problem}")
    return refusals


def _refusal(
    repository: str,
    entry: Mapping[str, Any],
    config: Mapping[str, Any],
    receipts: Path,
    spec_text: str | None,
) -> str | None:
    path = receipt_path(repository, receipts)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return f"no promotion receipt at {path}"
    except (OSError, ValueError) as error:
        return f"promotion receipt unreadable ({error.__class__.__name__})"
    if not isinstance(record, dict) or record.get("schema") != RECEIPT_SCHEMA:
        return f"promotion receipt is not {RECEIPT_SCHEMA}"
    if str(record.get("repository", "")).lower() != repository.lower():
        return f"promotion receipt names {record.get('repository')!r}"
    if record.get("verdict") != PROMOTE:
        return f"promotion receipt verdict is {record.get('verdict')!r}, not {PROMOTE}"
    recorded = record.get("entry")
    if not isinstance(recorded, dict) or recorded.get("mode") != "shadow":
        return "promotion receipt does not record the shadow entry it judged"
    if record.get("entry_digest") != _digest(recorded):
        return "promotion receipt entry digest does not match its entry"
    if {**recorded, "mode": "on"} != dict(entry):
        return "the entry changed since it was judged (only mode may change)"
    snapshot = record.get("snapshot")
    if not isinstance(snapshot, dict) or record.get("snapshot_digest") != _digest(
        snapshot
    ):
        return "promotion receipt snapshot is missing or its digest does not match"
    try:
        evidence = read_evidence(json.dumps(snapshot))
    except PromotionError as error:
        return str(error)
    judged_config = {**config, "repositories": {repository: recorded}}
    again = evaluate(
        repository, judged_config, evidence, str(record.get("evaluated_at")), spec_text
    )
    if again.verdict != PROMOTE:
        return f"the receipt's evidence re-evaluates to {again.verdict} (failed: {', '.join(again.failed())})"
    return None


#: Where a CLI path may point: this repository, or the system temp directory
#: (scratch evidence and test fixtures). Anything else is refused.
def _allowed_roots() -> tuple[Path, ...]:
    return (ROOT.resolve(), Path(tempfile.gettempdir()).resolve())


def confined(path: Path) -> Path:
    """``path`` resolved, refused unless it is inside an allowed root."""

    resolved = Path(path).resolve()
    for root in _allowed_roots():
        if resolved.is_relative_to(root):
            return resolved
    raise PromotionError(f"{path} is outside this repository and the temp directory")


def _repository(name: str) -> str:
    if not REPOSITORY_NAME.fullmatch(name):
        raise PromotionError(f"repository {name!r} is not owner/name")
    return name


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(confined(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise PromotionError(
            f"{path} unreadable ({error.__class__.__name__})"
        ) from None
    if not isinstance(data, dict):
        raise PromotionError(f"{path} is not an object")
    return data


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pr_class_promotion")
    sub = parser.add_subparsers(dest="command", required=True)
    ev = sub.add_parser("evaluate")
    ev.add_argument("--repository", required=True)
    ev.add_argument("--evidence", type=Path, help="count issue body or snapshot JSON")
    ev.add_argument("--now", default=None, help="evaluation time, UTC (default: now)")
    ev.add_argument("--config", type=Path, default=CONFIG)
    ev.add_argument("--receipts", type=Path, default=RECEIPTS)
    ev.add_argument(
        "--record", action="store_true", help="write the receipt on PROMOTE"
    )
    ck = sub.add_parser("check")
    ck.add_argument("--config", type=Path, default=CONFIG)
    ck.add_argument("--receipts", type=Path, default=RECEIPTS)
    args = parser.parse_args(argv)

    try:
        if args.command == "check":
            return _check(args)
        return _evaluate(args)
    except PromotionError as error:
        print(f"HOLD: {error}")
        return 1


def _check(args: argparse.Namespace) -> int:
    refusals = check_promotions(_load_json(args.config), confined(args.receipts))
    for line in refusals:
        print(f"REFUSED: {line}")
    if not refusals:
        print("OK: every mode-on repository is backed by a PROMOTE receipt")
    return 1 if refusals else 0


def _read_snapshot(evidence: Path | None) -> tuple[dict[str, Any] | None, str]:
    note = "no current shadow-mismatch snapshot (absent or superseded schema)"
    if evidence is None:
        return None, note
    text = confined(evidence).read_text(encoding="utf-8")
    try:
        return read_evidence(text), note
    except PromotionError as error:
        return None, str(error)


def _evaluate(args: argparse.Namespace) -> int:
    repository = _repository(args.repository)
    config = _load_json(args.config)
    now = args.now or datetime.now(timezone.utc).strftime(UTC_FORMAT)
    snapshot, note = _read_snapshot(args.evidence)
    spec_text = SPEC.read_text(encoding="utf-8") if SPEC.is_file() else None
    verdict = evaluate(repository, config, snapshot, now, spec_text, note)
    for line in verdict.lines():
        print(line)
    if args.record and verdict.verdict == PROMOTE and snapshot is not None:
        path = receipt_path(repository, confined(args.receipts))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(receipt(verdict, config, snapshot), indent=1, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        print(f"receipt: {path}")
    return 0 if verdict.verdict == PROMOTE else 1


if __name__ == "__main__":
    sys.exit(main())

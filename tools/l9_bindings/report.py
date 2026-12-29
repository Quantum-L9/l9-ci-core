"""``report``: one convergence report per run, from the census and every leg's verdicts.

``binding-converge.yml`` runs the census in its ``plan`` job and one converge
leg per consumer; each writes its document as an artifact. This stage merges
them into ``l9.binding-convergence/v1`` (AGENTS.md section 86), the run's one
feed of convergence evidence:

* every binding's state, target and reason, per consumer;
* the drift age of each drifted or blocked binding: the time since its
  target commit was committed (one REST read per distinct target and
  producer);
* the census summary: Core references managed, excepted, obsolete, broken,
  unexplained, and coverage;
* outcome counts (merged, delivered, proposed, blocked);
* manual Core self-pin advances: commits since the section 86 date that
  changed ``org-ci.yml`` and were not authored by the engine's App. The
  target is zero; a non-zero count is a measured gap, not a failure.

It fails (exit 1) only when the census found an unexplained Core reference:
the "no unexplained pins" gate runs after convergence and never blocks it.
"""

from __future__ import annotations

import datetime
import json
import pathlib
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

from . import core_ref, model

SCHEMA = "l9.binding-convergence/v1"
#: The engine's own commits (its App's bot account).
ENGINE_AUTHOR = "repo-birth[bot]"
#: Manual advances are counted from the day the engine took over Core's tag
#: and every eligible pin (AGENTS.md section 86).
SINCE = "2026-12-22T00:00:00Z"
DRIFTING = ("drifted", "blocked", "proposed", "unproven")

Reader = Callable[[str, str], tuple[int, Any]]


def _verdict_files(folder: pathlib.Path) -> Iterable[tuple[str, list[dict[str, Any]]]]:
    # One directory per leg artifact (download-artifact without merge-multiple:
    # every leg names its file l9-verdicts.json).
    for path in sorted(folder.rglob("*.json")):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(document, dict) and isinstance(document.get("verdicts"), list):
            yield str(document.get("consumer") or path.stem), document["verdicts"]


def _committed(
    producer: str, sha: str, token: str, read: Reader
) -> datetime.datetime | None:
    status, body = read(f"https://api.github.com/repos/{producer}/commits/{sha}", token)
    if status != 200 or not isinstance(body, dict):
        return None
    stamp = ((body.get("commit") or {}).get("committer") or {}).get("date")
    try:
        return datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None


def manual_advances(token: str, read: Reader) -> list[dict[str, str]]:
    """Commits to Core's org-ci.yml since ``SINCE`` not authored by the engine."""
    url = (
        f"https://api.github.com/repos/{model.CORE_REPOSITORY}/commits"
        f"?path={core_ref.QUALIFIED_WORKFLOW}&since={SINCE}&per_page=100"
    )
    status, body = read(url, token)
    if status != 200 or not isinstance(body, list):
        return [{"sha": "-", "author": "-", "subject": f"unreadable ({status})"}]
    found = []
    for entry in body:
        author = ((entry.get("author") or {}).get("login")) or "-"
        if author == ENGINE_AUTHOR:
            continue
        subject = str((entry.get("commit") or {}).get("message", "")).split("\n", 1)[0]
        found.append(
            {
                "sha": str(entry.get("sha", ""))[:12],
                "author": author,
                "subject": subject,
            }
        )
    return found


def build(
    census: dict[str, Any] | None,
    verdict_folder: pathlib.Path,
    token: str,
    read: Reader,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.datetime.now(datetime.UTC)
    consumers: dict[str, list[dict[str, Any]]] = {}
    outcomes: Counter[str] = Counter()
    ages: dict[tuple[str, str], datetime.datetime | None] = {}
    for consumer, verdicts in _verdict_files(verdict_folder):
        rows = []
        for verdict in verdicts:
            state = str(verdict.get("state"))
            outcomes[state] += 1
            row = {
                key: verdict.get(key)
                for key in (
                    "id",
                    "class",
                    "producer",
                    "state",
                    "current",
                    "target",
                    "detail",
                )
            }
            target = verdict.get("target") or verdict.get("commit")
            if state in DRIFTING and isinstance(target, str) and core_ref._full(target):
                key = (str(verdict.get("producer")), target)
                if key not in ages:
                    ages[key] = _committed(key[0], target, token, read)
                committed = ages[key]
                row["drift_age_hours"] = (
                    round((now - committed).total_seconds() / 3600, 1)
                    if committed
                    else None
                )
            rows.append(row)
        consumers[consumer] = rows
    summary = (census or {}).get("summary") or {}
    return {
        "schema": SCHEMA,
        "generated_at": now.isoformat(timespec="seconds"),
        "census": summary or None,
        "census_read": census is not None,
        "outcomes": dict(sorted(outcomes.items())),
        "manual_core_advances_since": SINCE,
        "manual_core_advances": manual_advances(token, read),
        "consumers": consumers,
        "unreadable": (census or {}).get("unreadable", []),
        "broken": [
            r
            for r in (census or {}).get("references", [])
            if r.get("class") == "broken"
        ],
        "unexplained": [
            r
            for r in (census or {}).get("references", [])
            if r.get("class") == "unexplained"
        ],
    }


def lines(report: dict[str, Any]) -> Iterable[str]:
    census = report.get("census") or {}
    yield f"## Binding convergence ({report['schema']})"
    if report.get("census_read"):
        yield (
            f"Core references {census.get('core_references')}: coverage "
            f"{census.get('core_coverage', 0):.0%}, unexplained "
            f"{census.get('core_unexplained')}, broken {census.get('broken')}, "
            f"excepted {census.get('excepted')}"
        )
    else:
        yield "census: NOT READ this run (coverage unknown)"
    yield "outcomes: " + ", ".join(f"{k} {v}" for k, v in report["outcomes"].items())
    manual = report["manual_core_advances"]
    yield f"manual Core pin advances since {report['manual_core_advances_since']}: {len(manual)}"
    for entry in manual:
        yield f"  - {entry['sha']} {entry['author']}: {entry['subject']}"
    for consumer, rows in sorted(report["consumers"].items()):
        for row in rows:
            if row["state"] in ("converged",):
                continue
            age = row.get("drift_age_hours")
            yield (
                f"{consumer} {row['id']} {row['state']}"
                + (f" (target committed {age} h ago)" if age is not None else "")
                + f": {str(row.get('detail') or '')[:200]}"
            )
    for entry in report["unreadable"]:
        yield f"not read by the census: {entry}"
    for entry in report["broken"]:
        yield f"broken: {entry['repository']} {entry['file']}:{entry['line']} {entry['surface']}@{entry['ref']}"
    for entry in report["unexplained"]:
        yield f"UNEXPLAINED: {entry['repository']} {entry['file']}:{entry['line']} {entry['surface']}@{entry['ref']} - {entry['reason']}"


def failed(report: dict[str, Any]) -> bool:
    return bool(report["unexplained"])

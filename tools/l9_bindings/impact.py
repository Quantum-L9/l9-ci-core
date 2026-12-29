"""Topology's published change impact beside the engine's own verdicts (advisory).

Topology keeps, for each unit it publishes, one ``l9.change-impact/v1`` document: which
consumers a producer's change reaches, and whether now (``CURRENT``), once a pin moves
(``LATENT``), or not knowable (``UNDETERMINED``). It is an artifact of the publishing
run (Topology ADR-0073). The engine decides the same question for a pin from the pin
itself. ``report`` sets the two side by side, so their agreement is measured before
anything is allowed to rely on it.

It decides nothing: no pin, gate, exit code or check reads it. What it cannot tell stays
apart from agreement. A pin no document covers is ``not_observed``, never unaffected; a
document about another producer commit is ``other_revision``; an ``UNDETERMINED`` timing
is ``undetermined``.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import zipfile
from collections import Counter
from collections.abc import Callable
from typing import Any

from . import core_ref

SCHEMA = "l9.change-impact/v1"
DOCUMENT = "change-impact.json"
ARTIFACT = re.compile(r"topology-change-impact-\d+-\d+-([A-Za-z0-9._-]+)")
#: 100 artifacts a page; documents are kept 14 days.
PAGES = 20
#: A document larger than this is not read (the largest seen is 4 MB).
MAXIMUM_BYTES = 200_000_000

AGREES, DIFFERS = "agrees", "differs"
UNDETERMINED, OTHER_REVISION = "undetermined", "other_revision"
NOT_OBSERVED = "not_observed"
#: The engine's states in which it read a pin that is not at the target.
BEHIND = ("drifted", "blocked", "proposed", "unproven", "merged", "delivered")
#: The states in which this run moved the pin: ``current`` is what it was before.
MOVED = ("merged", "delivered")

Api = Callable[[str], bytes]


class ImpactError(RuntimeError):
    """The published documents could not be read."""


def github(token: str) -> Api:
    """``gh api``, which follows an artifact's redirect without the token."""

    def call(path: str) -> bytes:
        result = subprocess.run(
            ["gh", "api", path],
            check=False,
            capture_output=True,
            timeout=120,
            env={**os.environ, "GH_TOKEN": token},
        )
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", "replace").strip()[:200]
            raise ImpactError(f"GET {path}: {detail}")
        return result.stdout

    return call


def _newest(repository: str, api: Api) -> dict[str, dict[str, Any]]:
    """The newest live document artifact of each unit, from default-branch runs."""
    newest: dict[str, dict[str, Any]] = {}
    for page in range(1, PAGES + 1):
        listed = json.loads(
            api(f"repos/{repository}/actions/artifacts?per_page=100&page={page}")
        )["artifacts"]
        for artifact in listed:
            match = ARTIFACT.fullmatch(artifact["name"])
            run = artifact.get("workflow_run") or {}
            if (
                match is None
                or artifact["expired"]
                or run.get("head_branch") != "main"
                or run.get("head_repository_id") != run.get("repository_id")
            ):
                continue
            held = newest.get(match[1])
            if held is None or artifact["created_at"] > held["created_at"]:
                newest[match[1]] = artifact
        if len(listed) < 100:
            return newest
    raise ImpactError(f"{repository} lists more artifacts than are read")


def _document(repository: str, artifact: dict[str, Any], api: Api) -> dict[str, Any]:
    archive = zipfile.ZipFile(
        io.BytesIO(api(f"repos/{repository}/actions/artifacts/{artifact['id']}/zip"))
    )
    if archive.getinfo(DOCUMENT).file_size > MAXIMUM_BYTES:
        raise ImpactError(f"{artifact['name']} is too large to read")
    document = json.loads(archive.read(DOCUMENT))
    if not isinstance(document, dict) or document.get("schema_version") != SCHEMA:
        raise ImpactError(f"{artifact['name']} is not {SCHEMA}")
    return document


def collect(repository: str, api: Api) -> dict[str, Any]:
    """Every unit's newest document, or why there is none. It never raises."""
    result: dict[str, Any] = {"source": repository, "units": {}, "problems": []}
    try:
        newest = _newest(repository, api)
    except (
        ImpactError,
        OSError,
        subprocess.SubprocessError,
        KeyError,
        ValueError,
    ) as e:
        result["problems"].append(f"documents not listed: {e}")
        return result
    for unit, artifact in sorted(newest.items()):
        try:
            result["units"][unit] = {
                "published_at": artifact["created_at"],
                "document": _document(repository, artifact, api),
            }
        except (
            ImpactError,
            OSError,
            subprocess.SubprocessError,
            KeyError,
            ValueError,
            zipfile.BadZipFile,
        ) as e:
            result["problems"].append(f"{unit} not read: {e}")
    return result


def _pair(document: dict[str, Any], consumer: str, producer: str) -> dict[str, Any]:
    """What ``document`` says about ``consumer``'s pin of ``producer``."""
    ids = (f"repo:{consumer}", f"repo:{producer}")
    found: dict[str, Any] = {}
    for pin in document.get("pin_changes", []):
        if (pin["consumer_repository_id"], pin["producer_repository_id"]) == ids:
            found["status"] = pin.get("after_revision_status")
            found["refs"] = pin.get("after_refs", [])
    for reached in document.get("affected_consumers", []):
        if (reached["consumer_repository_id"], reached["changed_repository_id"]) == ids:
            found["timing"], found["reason"] = reached["timing"], reached["reason"]
    for change in document.get("repository_changes", []):
        if found and change["repository_id"] == ids[1]:
            found["observed"] = str(change.get("after_revision")).removeprefix("git:")
    return found


def judge(row: dict[str, Any], consumer: str, impact: dict[str, Any]) -> dict[str, Any]:
    """The engine's verdict on one commit pin against the published documents."""
    pairs = [
        pair
        for unit in impact["units"].values()
        if (pair := _pair(unit["document"], consumer, str(row.get("producer"))))
    ]
    if not pairs:
        return {"judged": NOT_OBSERVED}
    if len(pairs) > 1:
        return {"judged": UNDETERMINED, "reason": "more than one unit covers this pin"}
    pair = pairs[0]
    said: dict[str, Any] = {
        key: pair[key] for key in ("timing", "status", "reason") if key in pair
    }
    current, target = row.get("current"), row.get("target")
    at = pair.get("timing") == "CURRENT" or pair.get("status") == "MATCHES_OBSERVED"
    behind = (
        pair.get("timing") == "LATENT" or pair.get("status") == "DIFFERS_FROM_OBSERVED"
    )
    if at == behind:
        return {"judged": UNDETERMINED, **said}
    if at and row.get("state") in MOVED and target in pair.get("refs", []):
        # The document was published after the merge, and sees the pin at its target.
        return {"judged": AGREES, **said}
    if "refs" in pair and current not in pair["refs"]:
        return {"judged": OTHER_REVISION, **said}
    # A pin that matches the observed producer is itself the observed commit.
    if (current if at else pair.get("observed")) != target:
        return {"judged": OTHER_REVISION, **said}
    engine_behind = row.get("state") in BEHIND
    if not engine_behind and row.get("state") != "converged":
        return {"judged": UNDETERMINED, **said}
    return {"judged": AGREES if engine_behind == behind else DIFFERS, **said}


def annotate(report: dict[str, Any], impact: dict[str, Any]) -> None:
    """Set each commit pin's comparison in ``report``, and the counts of all."""
    judged: Counter[str] = Counter()
    for consumer, rows in report["consumers"].items():
        for row in rows:
            target = row.get("target")
            if isinstance(target, str) and core_ref._full(target):
                row["change_impact"] = judge(row, consumer, impact)
                judged[row["change_impact"]["judged"]] += 1
    report["change_impact"] = {
        "advisory": True,
        "source": impact["source"],
        "problems": impact["problems"],
        "units": {
            unit: {
                "published_at": held["published_at"],
                "after_packet": held["document"]["after"]["packet_id"],
                "counts_by_timing": held["document"].get("counts_by_timing", {}),
                "unresolved": len(held["document"].get("unresolved_impacts", [])),
            }
            for unit, held in impact["units"].items()
        },
        "judged": dict(sorted(judged.items())),
    }


def lines(report: dict[str, Any]) -> list[str]:
    """The comparison for the run summary. Only a difference names its pin."""
    impact = report.get("change_impact")
    if impact is None:
        return []
    counts = ", ".join(f"{k} {v}" for k, v in impact["judged"].items()) or "no pins"
    out = [f"Topology change impact (advisory, {len(impact['units'])} units): {counts}"]
    out += [f"  {problem}" for problem in impact["problems"]]
    for consumer, rows in sorted(report["consumers"].items()):
        out += [
            f"  DIFFERS {consumer} {row['id']}: engine {row['state']}, "
            f"topology {row['change_impact'].get('reason') or row['change_impact'].get('status')}"
            for row in rows
            if row.get("change_impact", {}).get("judged") == DIFFERS
        ]
    return out

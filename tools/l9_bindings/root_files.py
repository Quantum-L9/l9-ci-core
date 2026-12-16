"""The protected-root stamp a binding proposal's body carries (MC-A552).

A consumer may protect repository-root files as append-only: Cursor-Governance
declares them in ``ops/config/root-file-protection.json`` (``protected_files``
entries with ``rule: additive_only``), and its required "Root-file append-only
gate" fails a pull request that touches one unless the body carries the
template stamp (``pr_template.stamp``, ``<!-- L9_PROTECTED_ROOT_PR -->``). A
binding refresh can append to such a file (Cursor-Governance's memory pin
refresh adds a pin record to ``AGENTS.md`` and ``CANONICAL_LAW.md``), so a
proposal the engine opens would fail that gate on every bump.

:func:`stamp_for` returns the stamp exactly when the proposal's own changed
paths include a declared additive_only file, read from the consumer's own
checkout. A consumer without the file, one whose file is unreadable or not in
that shape, or a proposal that touches no such path gets no stamp: the gate is
the consumer's and still judges the body, so a missing stamp stays visible
there rather than being guessed here. The stamp attests only that the body is
the protected-root form; it grants nothing and replaces no review.
"""

from __future__ import annotations

import json
import pathlib
from collections.abc import Iterable

PATH = pathlib.Path("ops/config/root-file-protection.json")
ADDITIVE_ONLY = "additive_only"


def _contract(workspace: pathlib.Path) -> tuple[frozenset[str], str] | None:
    """(additive_only paths, stamp) from the consumer's contract, or None."""
    try:
        document = json.loads((workspace / PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):  # ValueError covers UnicodeDecodeError and bad JSON
        return None
    if not isinstance(document, dict):
        return None
    template = document.get("pr_template")
    stamp = template.get("stamp") if isinstance(template, dict) else None
    files = document.get("protected_files")
    if not isinstance(stamp, str) or not stamp.strip() or not isinstance(files, list):
        return None
    paths = frozenset(
        entry["path"]
        for entry in files
        if isinstance(entry, dict)
        and entry.get("rule") == ADDITIVE_ONLY
        and isinstance(entry.get("path"), str)
    )
    return paths, stamp.strip()


def touched(workspace: pathlib.Path, changed: Iterable[str]) -> list[str]:
    """The declared additive_only paths among ``changed``, sorted."""
    contract = _contract(workspace)
    if contract is None:
        return []
    paths, _ = contract
    return sorted(paths.intersection(changed))


def stamp_for(workspace: pathlib.Path, changed: Iterable[str]) -> str | None:
    """The stamp when ``changed`` touches a declared additive_only file, else None."""
    contract = _contract(workspace)
    if contract is None:
        return None
    paths, stamp = contract
    return stamp if paths.intersection(changed) else None

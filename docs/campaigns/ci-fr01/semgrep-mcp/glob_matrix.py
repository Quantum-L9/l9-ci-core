#!/usr/bin/env python3
"""Evaluate Semgrep's rule-path matching over a pattern x path matrix.

Evidence script for docs/campaigns/ci-fr01/SEMGREP-MCP.md; never run by a
workflow. Run with the interpreter of the install under test. Every pattern
is expanded by that install's ``TargetManager.preprocess_path_patterns`` and
matched with its ``TargetManager._globmatch`` (wcmatch ``glob.globmatch``,
GLOBSTAR | DOTGLOB). Run the same Semgrep with two wcmatch versions and diff
the output: equal output means the wcmatch override is behaviour-neutral for
every pattern and path in the matrix.

    <install>/bin/python glob_matrix.py PATTERNS_FILE PATHS_FILE

Both files hold one entry per line. Prints the wcmatch version, the matrix
size, the number of true cells and a sha256 over every (pattern, path, bit)
cell, then the true cells.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import inspect
import sys
from pathlib import Path

from semgrep.target_manager import TargetManager


def expand(pattern: str) -> list[str]:
    function = TargetManager.preprocess_path_patterns
    if "legacy_rule_filtering" in inspect.signature(function).parameters:
        return function(
            rule_id="matrix",
            patterns=[pattern],
            is_include=True,
            legacy_rule_filtering=True,
        )
    return function([pattern])


def main(argv: list[str]) -> int:
    patterns = [p for p in Path(argv[1]).read_text(encoding="utf-8").split("\n") if p]
    paths = [p for p in Path(argv[2]).read_text(encoding="utf-8").split("\n") if p]
    digest = hashlib.sha256()
    hits = []
    for pattern in patterns:
        globs = expand(pattern)
        for path in paths:
            bit = any(TargetManager._globmatch(path, g) for g in globs)
            digest.update(f"{pattern}\0{path}\0{int(bit)}\n".encode())
            if bit:
                hits.append(f"{pattern}\t{path}")
    print(f"wcmatch {importlib.metadata.version('wcmatch')}")
    print(
        f"cells {len(patterns) * len(paths)} ({len(patterns)} patterns x {len(paths)} paths)"
    )
    print(f"true {len(hits)}")
    print(f"sha256 {digest.hexdigest()}")
    print("\n".join(hits))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

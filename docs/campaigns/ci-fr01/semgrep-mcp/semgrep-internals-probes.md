# Semgrep-internals probes (documentation, not Core code)
These two probes import the installed Semgrep's own `semgrep.target_manager`, so they are
kept here as text, never as a Core `.py` file: Core does not import Semgrep
(`tests/architecture/test_forbidden_sdk_ownership.py`; Semgrep belongs to l9-ci-sdk).
To rerun one, save the block to a scratch file outside the repository and run it with the
interpreter of the Semgrep install under test, as each docstring says. Results are quoted in
[`../SEMGREP-MCP.md`](../SEMGREP-MCP.md).

## `rule_targets.py`

```python
#!/usr/bin/env python3
"""Per-rule target sets, computed by the installed Semgrep's own filter code.

Evidence script for docs/campaigns/ci-fr01/SEMGREP-MCP.md; never run by a
workflow. Run it with the interpreter of the Semgrep install under test: it
imports that install's ``semgrep.target_manager`` and applies each rule's
``paths.include`` / ``paths.exclude`` exactly as
``TargetManager.filter_includes`` / ``filter_excludes`` do
(``preprocess_path_patterns`` -> ``_globmatch``, i.e. wcmatch
``glob.globmatch`` with GLOBSTAR | DOTGLOB), over the checkout's tracked
files as project paths ("/" + repository-relative path). Prints one JSON
object: {rule_id: [kept paths]}.

    <install>/bin/python rule_targets.py CHECKOUT RULEFILE [RULEFILE ...]
"""

from __future__ import annotations

import inspect
import json
import subprocess
import sys
from pathlib import Path

from ruamel.yaml import YAML  # in Semgrep's own closure; PyYAML is not
from semgrep.target_manager import TargetManager


def expand(rule_id: str, patterns: list[str], is_include: bool) -> list[str]:
    function = TargetManager.preprocess_path_patterns
    if "legacy_rule_filtering" in inspect.signature(function).parameters:
        # Semgrep <= 1.186: TargetManager.legacy_rule_filtering defaults to True.
        return function(
            rule_id=rule_id,
            patterns=patterns,
            is_include=is_include,
            legacy_rule_filtering=True,
        )
    return function(list(patterns))


def main(argv: list[str]) -> int:
    checkout = Path(argv[1])
    tracked = (
        subprocess.run(  # noqa: S603, S607 - fixed argv
            ["git", "-C", str(checkout), "ls-files", "-z"],
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .split("\0")
    )
    paths = ["/" + p for p in tracked if p]
    kept_by_rule: dict[str, list[str]] = {}
    for rule_file in argv[2:]:
        text = (checkout / rule_file).read_text(encoding="utf-8")
        rules = YAML(typ="safe").load(text)["rules"]
        for rule in rules:
            spec = rule.get("paths") or {}
            kept = list(paths)
            includes = spec.get("include") or []
            if includes:
                globs = expand(rule["id"], includes, True)
                kept = [
                    p
                    for p in kept
                    if any(TargetManager._globmatch(p, g) for g in globs)
                ]
            excludes = spec.get("exclude") or []
            if excludes:
                globs = expand(rule["id"], excludes, False)
                kept = [
                    p
                    for p in kept
                    if not any(TargetManager._globmatch(p, g) for g in globs)
                ]
            kept_by_rule[rule["id"]] = sorted(kept)
    json.dump(kept_by_rule, sys.stdout, indent=1, sort_keys=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
```

## `glob_matrix.py`

```python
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
```

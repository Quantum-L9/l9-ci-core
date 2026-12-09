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

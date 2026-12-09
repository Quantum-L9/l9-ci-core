#!/usr/bin/env python3
"""Run each fleet consumer rulepack over its own repository with N installs.

Evidence script for docs/campaigns/ci-fr01/SEMGREP-MCP.md; never run by a
workflow. A consumer rulepack (l9-ci-sdk ADR 0021) must give every rule a
``paths.include``, so consumer runs are where Semgrep's Python-side wcmatch
filtering is live. The consumer execution keeps the repository's
``.semgrepignore`` and inline ``nosemgrep`` (only central required runs
disable them), so no --disable-nosem here.

    consumer_diff.py INSTALLS OUTDIR CHECKOUT=RULEFILE[,RULEFILE] ...
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def scan(install: Path, checkout: Path, rule_files: list[str], report: Path) -> dict:
    argv = [str(install / "bin" / "semgrep"), "scan", "--json-output", str(report)]
    for rule_file in rule_files:
        argv += ["--config", rule_file]
    argv += ["--timeout", "30", "--timeout-threshold", "0", "--", "."]
    allowed = {"PATH", "HOME", "TMPDIR", "TEMP", "TMP"}
    env = {k: v for k, v in os.environ.items() if k in allowed}
    done = subprocess.run(  # noqa: S603 - fixed argv, no shell
        argv,
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    data = json.loads(report.read_text(encoding="utf-8"))
    return {
        "exit": done.returncode,
        "results": sorted(
            [r["check_id"], r["path"], r["start"]["line"], r["start"]["col"]]
            for r in data["results"]
        ),
        "scanned": sorted(data["paths"]["scanned"]),
        "errors": len(data["errors"]),
    }


def main(argv: list[str]) -> int:
    installs = [Path(p) for p in argv[1].split(",")]
    outdir = Path(argv[2])
    outdir.mkdir(parents=True, exist_ok=True)
    differs = False
    for spec in argv[3:]:
        checkout_text, _, files = spec.partition("=")
        checkout = Path(checkout_text)
        rows = {}
        for install in installs:
            report = outdir / f"{checkout.name}.{install.name}.json"
            rows[install.name] = scan(install, checkout, files.split(","), report)
            row = rows[install.name]
            print(
                f"{checkout.name} {install.name}: findings={len(row['results'])} "
                f"scanned={len(row['scanned'])} errors={row['errors']} exit={row['exit']}"
            )
        names = list(rows)
        for name in names[1:]:
            if rows[name] != rows[names[0]]:
                print(f"  {checkout.name}: {names[0]} vs {name} DIFFER")
        if rows[names[-2]] != rows[names[-1]]:
            differs = True
    print("judged last two installs:", "DIFFERENT" if differs else "IDENTICAL")
    return 1 if differs else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

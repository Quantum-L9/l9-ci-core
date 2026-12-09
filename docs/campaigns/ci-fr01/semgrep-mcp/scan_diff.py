#!/usr/bin/env python3
"""Differential Semgrep scan: same rules, same corpus, same flags, N installs.

Evidence script for docs/campaigns/ci-fr01/SEMGREP-MCP.md; never run by a
workflow. Runs ``semgrep scan`` the way the l9-ci-sdk provider builds it
(environment reduced to PATH, HOME, TMPDIR, TEMP, TMP; cwd = corpus;
--disable-nosem, --timeout 30, --timeout-threshold 0, --exclude .l9/runtime,
end-of-options, ".") for each install and language, then compares targets
scanned, targets skipped, findings and errors.

    scan_diff.py INSTALLS CORPORA OUTDIR RULES_DIR SDK_RULESETS

INSTALLS and CORPORA are comma-separated paths. RULES_DIR holds the frozen
registry rules (registry-python.yml, registry-typescript.yml); SDK_RULESETS is
an SDK checkout's ``l9_ci/rulesets/semgrep``. The last two installs are the
judged pair and must be identical on every key.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

KEYS = ("scanned", "skipped", "results", "errors", "exit")


def normalize(report: dict) -> dict:
    results = sorted(
        [
            r["check_id"],
            r["path"],
            r["start"]["line"],
            r["start"]["col"],
            r["end"]["line"],
            r["end"]["col"],
            hashlib.sha256(r["extra"].get("lines", "").encode()).hexdigest()[:16],
        ]
        for r in report.get("results", [])
    )
    paths = report.get("paths", {})
    errors = sorted(
        [e.get("type", ""), str(e.get("path", "")), str(e.get("rule_id", ""))]
        for e in report.get("errors", [])
    )
    skipped = sorted(
        [s.get("path", ""), s.get("reason", "")] for s in paths.get("skipped") or []
    )
    return {
        "scanned": sorted(paths.get("scanned", [])),
        "skipped": skipped,
        "results": results,
        "errors": errors,
    }


def run(install: Path, corpus: Path, configs: list[Path], out: Path) -> dict:
    report = out.with_suffix(".raw.json")
    argv = [str(install / "bin" / "semgrep"), "scan", "--json-output", str(report)]
    for config in configs:
        argv += ["--config", str(config)]
    argv += ["--exclude", ".l9/runtime", "--disable-nosem"]
    argv += ["--timeout", "30", "--timeout-threshold", "0", "--", "."]
    allowed = {"PATH", "HOME", "TMPDIR", "TEMP", "TMP"}
    env = {k: v for k, v in os.environ.items() if k in allowed}
    done = subprocess.run(  # noqa: S603 - fixed argv, no shell
        argv,
        cwd=corpus,
        env=env,
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    if not report.exists():
        tail = done.stderr[-2000:]
        raise SystemExit(
            f"{install.name} {corpus.name}: no report ({done.returncode})\n{tail}"
        )
    data = normalize(json.loads(report.read_text(encoding="utf-8")))
    data["exit"] = done.returncode
    out.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data


def main(argv: list[str]) -> int:
    installs = [Path(p) for p in argv[1].split(",")]
    corpora = [Path(p) for p in argv[2].split(",")]
    outdir, rules, sdk = Path(argv[3]), Path(argv[4]), Path(argv[5])
    configs = {
        "python": [rules / "registry-python.yml", sdk / "python"],
        "typescript": [rules / "registry-typescript.yml", sdk / "typescript"],
    }
    outdir.mkdir(parents=True, exist_ok=True)
    names = [i.name for i in installs]
    judged = names[-2], names[-1]
    differs = False
    for corpus in corpora:
        for language, config in configs.items():
            row = {
                i.name: run(
                    i,
                    corpus,
                    config,
                    outdir / f"{corpus.name}.{language}.{i.name}.json",
                )
                for i in installs
            }
            cells = " ".join(
                f"{n}[scanned={len(row[n]['scanned'])} skipped={len(row[n]['skipped'])} "
                f"findings={len(row[n]['results'])} errors={len(row[n]['errors'])} "
                f"exit={row[n]['exit']}]"
                for n in names
            )
            print(f"{corpus.name}/{language}: {cells}")
            for n in names[1:]:
                for key in KEYS:
                    if row[n][key] != row[names[0]][key]:
                        print(f"  differs {names[0]} vs {n}: {key}")
            for key in KEYS:
                if row[judged[0]][key] != row[judged[1]][key]:
                    differs = True
                    print(f"  JUDGED PAIR DIFFERS {judged[0]} vs {judged[1]}: {key}")
    print(
        f"judged {judged[0]} vs {judged[1]}: {'DIFFERENT' if differs else 'IDENTICAL'}"
    )
    return 1 if differs else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

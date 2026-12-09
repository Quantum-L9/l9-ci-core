#!/usr/bin/env python3
"""Build the synthetic targeting corpus and rulepack for the wcmatch proof.

Evidence script for docs/campaigns/ci-fr01/SEMGREP-MCP.md; never run by a
workflow. Semgrep's Python layer uses wcmatch only for a rule's
``paths.include`` / ``paths.exclude`` (target_manager.py
filter_includes/filter_excludes -> globfilter -> glob.globmatch with
GLOBSTAR | DOTGLOB). The rules Core composes today declare no ``paths``, so
this corpus exercises that code end to end: every rule matches every line
(``pattern-regex: '.+'``) and differs only in its ``paths``, so the set of
files a rule reports is exactly the set wcmatch let through.

    make_glob_corpus.py OUTDIR      # writes OUTDIR/corpus and OUTDIR/rules.yml
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

FILES = [
    "a.py",
    "b.ts",
    ".hidden.py",
    ".dir/x.py",
    ".dir/.y.ts",
    "src/main.py",
    "src/app/main.ts",
    "src/app/deep/er/est/z.py",
    "tests/test_a.py",
    "tests/unit/test_b.ts",
    "test/c.py",
    "vendor/lib.py",
    "src/vendor/lib.ts",
    "node_modules/m/index.ts",
    "build/out.py",
    "a b/space name.py",
    "br[ack]et/f.py",
    "brace{x,y}/f.ts",
    "star*dir/f.py",
    "q?mark/f.ts",
    "unicodé/ü.py",
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaab/x.py",
    "a.b.c.d/e.f.g.py",
    "src/x.test.ts",
    "src/x.spec.py",
    "docs/conf.py",
    ".github/scripts/s.py",
    "migrations/0001_init.py",
    "pkg/__init__.py",
    "pkg/sub/__main__.py",
    "-dash/f.py",
    "UPPER/Case.PY.py",
]

PATTERNS = [
    "tests/",
    "test_*.py",
    "*.test.ts",
    "/src",
    "/src/",
    "src/app",
    "**/vendor/**",
    "vendor",
    "node_modules/",
    ".dir",
    ".*",
    "*.py",
    "**/*.ts",
    "deep/**/z.py",
    "/docs/conf.py",
    "a b",
    "br[ack]et",
    "br\\[ack\\]et",
    "[ab].py",
    "[!a].py",
    "*/*/*.py",
    "a*b*c*d*",
    "*a*a*a*a*a*b*",
    "**/**/**/z.py",
    "src/**/*.ts",
    "*.spec.*",
    "migrations/*",
    "pkg/**/__*__.py",
    "-dash",
    "UPPER/*.py",
    "unicodé",
    "?.py",
    "**",
    "star*dir",
    "q?mark",
]


def main(argv: list[str]) -> int:
    out = Path(argv[1])
    corpus = out / "corpus"
    for name in FILES:
        path = corpus / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("value = 1\n", encoding="utf-8")
    rules = []
    for index, pattern in enumerate(PATTERNS):
        for mode in ("include", "exclude"):
            for language in ("python", "typescript"):
                rules.append(
                    {
                        "id": f"glob-{index:02d}-{mode}-{language}",
                        "message": f"{mode} {pattern!r}",
                        "severity": "INFO",
                        "languages": [language],
                        "pattern-regex": ".+",
                        "paths": {mode: [pattern]},
                    }
                )
    # JSON is valid YAML; it keeps every pattern byte exact.
    (out / "rules.yml").write_text(
        json.dumps({"rules": rules}, indent=1), encoding="utf-8"
    )
    print(f"{len(FILES)} files, {len(rules)} rules -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

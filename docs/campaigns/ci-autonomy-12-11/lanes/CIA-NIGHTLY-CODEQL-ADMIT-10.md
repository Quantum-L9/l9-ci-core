# CIA-NIGHTLY-CODEQL-ADMIT-10: lane spec

Campaign `ci-autonomy-12-11`, lane `CIA-NIGHTLY-CODEQL-ADMIT-10` (master
M-ASN-CI-240). Operator ruling 2026-12-12: of the repositories without
full-branch CodeQL since default setup went off org-wide, only these ten get it,
through Core's existing nightly CodeQL population.

- TypeScript: Quantum-Website-Cursor, SEO-Bot, Website-Bot
- Python: l9-cognitive-runtime, l9-constellation-ingest, l9-graphiti-memory,
  l9-observability-core, l9-pr-repair, Gate_SDK, Constellation.Gate

## SPEC

1. Add exactly these 10 to the nightly tier of `.l9/promotion-canary.json`, each
   with its correct language, in the same shape as the existing entries (#551
   added 13 that way). Add no other repository, and change no cadence or
   scheduler config.
2. For any of the 10 not yet in L9 CI, use the existing enrollment
   (`.l9/ci.json` plus its consumer declaration, as the existing members are),
   in Core only. Never re-enable default setup.
3. Tests: the population contains exactly these 10 more, with the right
   language each, and nothing else changed.
4. Read-only diagnosis: why org code-security configuration 283447 shows
   attachment `failed` on some repositories (REST GET only; no settings change).

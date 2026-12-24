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

## Record (amends AGENTS.md §71; the AGENTS.md section follows once the open SDK-pin PR that also appends there has merged)

- **Data:** ten nightly-only entries (`"canary": false`, branch `main`) in
  `.l9/promotion-canary.json`, the §71 shape. Private: Quantum-Website-Cursor,
  l9-cognitive-runtime, l9-constellation-ingest, Constellation.Gate. Public:
  SEO-Bot, Website-Bot, l9-graphiti-memory, l9-observability-core,
  l9-pr-repair, Gate_SDK. No cadence, scheduler or canary-leg change.
- **Languages:** detected from tracked files at run time by org-ci.yml's
  `codeql_scope` step; an entry carries none. Each `main` head was checked on
  2026-12-12: the three TypeScript repositories resolve `javascript`, and the
  seven Python repositories `python`. Repositories with workflows also get
  `actions`, and l9-graphiti-memory and l9-pr-repair also get `javascript`
  because they track JS/TS files.
- **Enrollment:** the sink plans from this declaration alone and never reads a
  consumer `.l9/ci.json`, so no consumer change is needed. Five of the ten
  (Quantum-Website-Cursor, l9-constellation-ingest, l9-graphiti-memory,
  l9-observability-core, l9-pr-repair) declare none today.
- **Result:** 6 canary legs, unchanged; 29 nightly legs (was 19).
- **Tests:** `tests/workflows/test_promotion_canary.py`
  (`DeclarationTests.test_the_committed_declaration`,
  `test_the_operator_admitted_codeql_population`) and
  `tests/tools/test_nightly_sink.py` (`PlanTests`).
- **Rollback:** remove the ten entries.

## Amendment, 2026-12-24: Quantum-Website-Cursor retired

The operator retired Quantum-Website-Cursor ("yes, take it off the list and
archive it"). Its entry is removed from `.l9/promotion-canary.json`, so the
nightly sink and the nightly full suite plan 28 legs. The canary's 6 legs are
unchanged.

`contract-policy.json` and `required-repositories.receipt.json` still name it.
Both are projected from the `Quantum-L9/.github` repository registry, so they
change when its lifecycle there does, not by hand.

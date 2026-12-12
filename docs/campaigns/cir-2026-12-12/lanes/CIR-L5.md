# CIR-L5: record that CodeQL default setup is off, and who sets the nightly coverage set

Campaign `cir-2026-12-12` (CTO-CI-RELIABILITY). Brief sha256
`64e0cafa921d06a9c59832ebfbf4af5c9f7187e5028da1ec0e0daec283df2a80` (CTO ASSIGN
CIR-A6). This lane changes documentation only. It touches no workflow, no
config, and nothing under `.l9/`.

Base: `origin/main` @ `7662a65c`. Governing projection:
`l9.projection/coding-agent-execution@1`, bundle `@acbd296b0714`.

## What changed in `docs/codeql-check.md`

| Acceptance criterion | Change |
|---|---|
| (c) records the org-config change with its UTC timestamp and the read-back | (c) now opens with the record. Configuration 283447 was set to `code_scanning_default_setup: disabled` at 2026-12-12T03:43:53Z and is still enforced, with no other setting changed. The read-back lists four repositories reporting `not-configured`, and two of them (`Cursor-Governance`, `l9-graphiti-memory`) re-attached and reporting `enforced`. |
| Earlier text stays as history, marked superseded, nothing deleted | The old (c) text follows unchanged, under *"Superseded by the entry above; kept as history (state before 2026-12-12T03:43:53Z)"*. That text is the "Confirmed enabled" list and the per-repository and organization UI steps. |
| The org-wide date matches the UTC record | The Migration paragraph's `(2026-12-11)` becomes `(2026-12-12T03:43:53Z, UTC; see (c))`. |
| One sentence: the nightly coverage set is an operator decision (2026-12-12), and `.l9/promotion-canary.json` is its record | Added at the end of that same paragraph: "The nightly coverage set is an operator decision (2026-12-12), and `.l9/promotion-canary.json` `repositories[]` is its record." |

The lane does not propose adding any repository to the coverage set. Per the
brief, the operator's decision is final.

## Evidence

The read-back comes from the operator (Founder, M2) through the brief. This
session re-read the two repositories it can reach, over REST on 2026-12-12:

```text
GET repos/Quantum-L9/l9-ci-core/code-scanning/default-setup          -> state=not-configured
GET repos/Quantum-L9/Cursor-Governance/code-scanning/default-setup   -> state=not-configured
GET repos/Quantum-L9/Cursor-Governance/code-security-configuration   -> status=enforced, configuration.id=283447, code_scanning_default_setup=disabled
```

`l9-ci-sdk` and `l9-graphiti-memory` were not re-read in this session. For
those two, the operator's read-back stands.

## Checks

- No test parses the text of `docs/codeql-check.md`. Its references are prose
  pointers in `tools/nightly_sink.py:343,378` and
  `tests/workflows/test_org_ci_codeql_job.py:3`.
- The repository's doc and lint checks run in the `make pr` gate. Their result
  is in the PR.
- Full suite: NOT RUN (gate). It is not relevant to a docs-only change.

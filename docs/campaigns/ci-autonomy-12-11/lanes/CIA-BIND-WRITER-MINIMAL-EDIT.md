# CIA-BIND-WRITER-MINIMAL-EDIT — a contract rewrite changes only the declared values

Campaign `ci-autonomy-12-11`, lane `CIA-BIND-WRITER-MINIMAL-EDIT`: defect D3 found by
`CIA-DEPLOYED-READINESS-QUALIFICATION` (P0-C, master M-ASN-CI-211; report l9-ci-core#556).

## SPEC

- `tools/l9_bindings/apply.py` `rewrite` changes only the bytes of the declared values that change; the
  document's layout, escapes and key order survive byte for byte (test).
- The edited text must parse back to exactly the intended document, else the write is refused (test).
- An unchanged document is not rewritten (test).
- Defect evidence: on the production engine (Core `6d5e866`) the converge of a Cursor-Governance
  fixture one version behind rewrote `ops/config/memory-binding.json` with `json.dumps(indent=2)`,
  expanding its compact arrays and its `—` escape; Cursor-Governance's own Biome 2.5.8 then refused
  the file (`Formatter would have printed the following content`, exit 1; the original passes, exit 0).
  With this change the same converge produces a six-line pin diff that Biome passes (exit 0).
  Transcripts: l9-ci-core#556 report, Appendix B.

## Decisions

| Decision | Choice | Why |
|---|---|---|
| Edit model | Locate each value's `[start, end)` span with a small JSON scanner (`value_spans`), replace only changed spans with `json.dumps(value, ensure_ascii=False)` | Python's `json` keeps no layout; re-serializing can never match every consumer's formatter. |
| Safety | `splice` re-parses the edited text and refuses unless it equals the intended document | A mislocated span can only refuse, never write a different document. |
| Duplicate keys | Edit the last occurrence | That is the value `json.loads` keeps, so the check stays exact. |

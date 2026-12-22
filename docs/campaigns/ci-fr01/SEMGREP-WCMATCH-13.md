# wcmatch 13.0.2 in the Semgrep lock (2026-12-22)

GHSA-5fhc-4v76-7q52, published 2026-12-22T18:42Z: in every wcmatch below 13.0.0, a glob
with several `**` takes polynomial time on a long path. Core pinned 11.2 as a declared
override (SEMGREP-MCP.md), so `Core toolchain audit` fails from that time on every run that
audits, `main`'s nightly included. Semgrep 1.188.0 itself allows only `wcmatch~=8.3`.

## Change

`locks/semgrep-1.188.0.txt`, regenerated:

```text
lock_semgrep.py --version 1.188.0 --override mcp==1.30.0 --override wcmatch==13.0.2
```

The generator resolves the whole closure again, so ten more pins moved: bracex 3.2.4 to
3.4 (wcmatch needs it), idna, markdown-it-py, protobuf, pygments, python-multipart,
sse-starlette 3.7.1 to 4.0.1, starlette, urllib3 and uvicorn. Semgrep, mcp and the count of
68 packages are unchanged. No audit exception is added.

## Proof that scans do not change

Both locks installed side by side, `--require-hashes --no-deps`, CPython 3.12;
`verify_closure.py` passes on the new one. Scripts: the appendix of SEMGREP-MCP.md.

| Check | Old lock | New lock |
|---|---|---|
| `glob_matrix.py`: 180 patterns (50 from 13 repositories' own rules) on 9,010 tracked paths | 1,621,800 cells, 16,884 true, sha256 `51e5416a…` | the same digest |
| `make_glob_corpus.py`: 140 path rules, 32 files | 875 findings | identical |
| SDK Python rules on l9-ci-core | 18 findings, 116 files | identical |
| SDK Python rules on Enrichment.Inference.Engine | 108 findings, 200 files, 2 errors | identical |
| `**/src/**/test/**/*.py` on a 1,265 byte path | 0.41 s | 0.00 s |
| `run_audit.sh` | 1 open | 105 packages audited, 0 open |

Identical means the same rule, file, lines and message for each finding, the same scanned
files and the same errors. The registry packs `p/python` and `p/typescript` were not run
here. SEMGREP-MCP.md found that none of their rules declares `paths`, which is the only
place Semgrep uses wcmatch.

## Delivery

The lock ships inside the pinned `install-semgrep` action. Consumers get it when the binding
engine next advances Core's self-pins. Rollback: revert.

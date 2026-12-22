# P2 L-F — why no nightly leg reuses, and the executed-inputs key

Contract: CI-SELECTIVE-REUSE-01/P2-REUSE-ACTIVATION (reissue 2). Gate B confirmed
by the founder 2026-12-22. State: **shadow**. Nothing is skipped.

## Why 0 of 28 legs reuse

Read from the leg receipts and reuse keys of nightlies 50612203896 (Core
`14569188`), 50778413742 (`1cac5af6`) and 51031810112 (`f0a4e02d`).

**16 of 28 legs stop before any key is compared**: their external drift is
unknown (AGENTS.md §81). The same 16 each night, by reason:

| Legs | Reason recorded by the leg |
|---|---|
| 4 | `requirements-ci.txt` has no hashes (Core's own stamp writes it so) |
| 2 | `gitleaks` in pre-commit and `semgrep` in `pyproject.toml` |
| 2 | `packages/llm-router/package.json` runs `npm audit` |
| 2 | `requirements-ci.txt` has no hashes, and the make surface runs `semgrep` |
| 2 | `pyproject.toml` has no lockfile (one also has an unhashed `requirements-ci.txt`) |
| 4 | another requirements file without hashes |

**The other 12 compare, and two coordinates always differ**: Core's tree, and the
commit of `Quantum-L9/.github`. The hypothesis was half right. Core's tree does
change daily, but narrowing it alone would still reuse nothing, because the
`.github` commit also changed on both nights.

For those 12 legs, from one night to the next:

| | 12-20 → 12-21 | 12-21 → 12-22 |
|---|---|---|
| the consumer itself moved (must run) | 4 | 8 |
| the source leg did not pass (must run) | 2 | 1 |
| only Core or `.github` moved | 6 | 3 |

## What changes

`nightly_same_inputs` compares `core_inputs_digest` and the consumer's registry
entry instead (docs/receipt-reuse.md, last section). `core_inputs_digest` is the
single definition of Core's executed inputs. L-H imports it through
`suite_receipt.reuse_module()`; the canary (L-E) executes other steps and needs its
own list.

## What it would have saved

Digest by nightly: `14569188` `8914b3d9`, `1cac5af6` `2fd00b6c`, `f0a4e02d`
`48d51da7`. All three differ, because each day changed `run.py`,
`analyze_receipt.py` or `.l9/pr-classes.json`. So on these nights the new key
**would have reused 0 of 28 legs as well**, and correctly. Since then `749e823` and
`e0d4c9b` keep `48d51da7`: a nightly on either would compare equal to 12-22's Core.

The ceiling is what the tables show: 12 legs, less those whose consumer moved. On
these two nights that was 6 and 3 of 28. Going further means resolving the 16 unknown
drifts, and the cheapest is Core's: hashes in the stamped `requirements-ci.txt`.
That is a stamp change to every consumer, so it is recorded here and not made.

## Before this can decide

1. At least three nightlies with `core_inputs` in their keys. The first cannot
   match, because its sources carry no `drift_inputs`.
2. No `MISMATCH` line. One is read as a wrong key until its cause is shown.
3. A decision on what the `.github` search cannot see (docs/receipt-reuse.md): a name
   built from smaller pieces, and a dependency that reads the repository itself. Until
   then a consumer the search clears is cleared on its text only.
4. An AGENTS.md amendment to §80 and §81, and a switch to turn the rule off.

## Verification

- `tests/tools/test_receipt_reuse.py`: an equal set of inputs would reuse; each
  executed file, an unlisted file, a file mode, the registry entry, the consumer, the
  image, the dependencies, a failed or reused source and a truncated tree each force
  the leg. Every case asserts the leg is still not skipped. `agrees` needs the leg's own
  receipt to be a pass, a failure inside the shadow leaves the decision as it was, and a
  script the Makefile runs that clones `Quantum-L9/.github` keeps its commit.
- The `.github` search on 16 consumers' default branches on 2026-12-22: 7 drop the
  commit; 9 keep it because a fixture, a script or a manifest names the repository.
- The digest from git objects equals the digest from GitHub's tree API for
  `749e823`.
- Full suite NOT RUN (gate): it is CI's.

Also corrected here: the refusal that said a push "verifies the whole suite", which
AGENTS.md §85 ended.

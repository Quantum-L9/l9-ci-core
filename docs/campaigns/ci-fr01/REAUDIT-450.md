# Re-audit lane spec: l9-ci-core#450

Brief-SHA256: e47262f82b0cfbd02455581c20174182a05ecf90dc9b7b2d9b4edbe2054e2994
Brief: B10-REAUDIT-SPECS (CI-FR01, FACTORY-RELIABILITY-01 / W7 CI Convergence). The digest is the sha256 of the brief text as dispatched to the builder, from `Brief-Kind: docs` through its last PUBLISH bullet, UTF-8, LF line endings, one trailing newline.
Written: 2026-12-09, at the head named below. Facts are those observed at that head; anything not observed is UNKNOWN.

- PR: Quantum-L9/l9-ci-core#450, "deps(uv): bump coverage from 7.17.3 to 7.18.0 in the python-minor-patch group" (Dependabot)
- Head at writing: `737298aee842dec187d61a239674fffe628a501e`
- Base: `main`

## Intended change

Advance the hash-pinned `coverage` requirement in `requirements-coverage.txt` from 7.17.3 to 7.18.0 and replace its `--hash=sha256:` list with the 7.18.0 distribution digests. No other requirement, file or workflow changes.

## Facts observed at the head

- Diff: 1 file, `requirements-coverage.txt`, +120 -120: the pin line `coverage==7.17.3` -> `coverage==7.18.0` and 119 `--hash=sha256:` lines replaced by 119 new ones. No other requirement line changes.
- The 119 added digests equal, as a set, the 119 `digests.sha256` values that PyPI's JSON API (`https://pypi.org/pypi/coverage/7.18.0/json`, `urls[]`) lists for coverage 7.18.0. None is missing on either side.
- Check runs at the head: 25 success, 1 neutral (`CodeQL`), 25 skipped, 0 failure, 0 pending. mergeable_state: clean.

## Acceptance criteria

1. The only dependency change is `coverage` 7.17.3 -> 7.18.0 in `requirements-coverage.txt`. No other file changes.
2. The set of `--hash=sha256:` digests for coverage 7.18.0 equals the set PyPI publishes for that release.
3. Every check run at the head is green (success, skipped or neutral) and none is pending.

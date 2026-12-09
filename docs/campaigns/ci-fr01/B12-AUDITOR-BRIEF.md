# Lane spec: B12-AUDITOR-BRIEF

Brief-SHA256: 732a3dab0d93829bb0565a90cc9fadaeae7fc1c928710c619ad413a9e062dc53
Brief: CTO ASSIGN B12-AUDITOR-BRIEF (M-CI-047), CI-FR01. The digest is the sha256 of the brief text as dispatched to the builder, from `Brief-Kind: docs` through `Echo M-CI-047.`, UTF-8, LF line endings, one trailing newline. HTML entities from transport are decoded (`&gt;` to `>`, `&lt;` to `<`). The base64 block is kept as one line.
Republished under CTO REMEDIATE M-CI-056, which supersedes l9-ci-core#481 (head `cb75b78361e86e52c85c4becf5233ee277215dc8`). That PR carried the same brief file without a lane spec.

## Objective

Master directive M-CI-008 (W6 continuity, no container-only state): commit the CI auditor's launch brief verbatim as `docs/campaigns/ci-core-pec-2026-12/lanes/AUDITOR.brief.md`. The audit trail then rests on a committed file, not on session state.

## Scope

Docs only. The lane changes two paths:

- `docs/campaigns/ci-core-pec-2026-12/lanes/AUDITOR.brief.md`: the brief, byte-exact.
- `docs/campaigns/ci-fr01/B12-AUDITOR-BRIEF.md`: this lane spec.

No code, test or workflow change, and no l9-ci-sdk copy. Cursor-Governance's `ops/scripts/validate_cto_grants.py` and the binding gate's `coding_agent_binding_gate._valid_auditor` check only the shape of `brief_sha256` in `cto-grants.json`, and no code in Cursor-Governance or l9-ci-core reads a `*.brief.md` file.

## Acceptance criteria

1. The sha256 of `docs/campaigns/ci-core-pec-2026-12/lanes/AUDITOR.brief.md` equals the `brief_sha256` in the merged `docs/campaigns/ci-core-pec-2026-12/cto-grants.json`: `0333eed30e89bae95553ec7d1ffd08fb8fbc851b7c9b908b156a8c4dc74293d4`, at 1543 bytes.
2. The brief's bytes are unmodified. It was decoded from the CTO's base64 and copied byte-for-byte from #481's head, and no formatter rewrites it: core's pre-commit runs only `ruff` and `ruff-format`, and no workflow runs prettier or markdownlint.
3. The change is docs only: the PR touches exactly the two paths under Scope.
4. Every check is green at the PR head.

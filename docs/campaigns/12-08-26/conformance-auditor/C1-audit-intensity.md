# C1: audit-intensity policy

Campaign `conformance-auditor-2026-12-08`, lane C1, repository `Quantum-L9/l9-ci-core`.

## Objective

Extend Core's existing diff-derived PR classification (`.l9/pr-classes.json`,
`tools/pr_class.py`) with an additive per-repository `audit_intensity` policy. Add a pure function
that computes a PR's audit intensity from the same changed-file inputs. The output is advisory:
no workflow consumes it yet.

| Tier | Audit | Typical changes |
|---|---|---|
| `routine` | deterministic CI only | documentation, isolated maintenance |
| `standard` | CI + targeted structural checks | ordinary implementation |
| `high_impact` | CI + a specialist LLM audit | contracts, shared SDKs, security boundaries |
| `critical` | an independent adversarial audit + executable probes | compiler, governance, cross-constellation work, Core shared workflows |

Source (advisory): Cursor-Governance `3ac557e`, `docs/campaigns/12-07-26/conformance-auditor/PR
Audit skill.md` §4, "Selective cognitive CI".

## Settled contract (master)

- `.l9/pr-classes.json` keeps schema `l9.pr-classes/v1`. The change is additive only: one new
  optional key per repository, `audit_intensity`. No existing key or meaning changes.
- Campaign `ci-core-analyze-01` keeps ownership of `mode` and the existing class keys.
- `org-ci.yml`, `nightly-sink.yml`, `promotion-canary.yml`, `shadow-mismatch.yml` and Core's
  expense judge are out of scope. Nothing reads the new key except the new function.

## Shape

```json
"audit_intensity": {
  "default": "standard",
  "rules": [
    {"tier": "critical", "paths": [".github/workflows/**"], "why": "Core shared workflows"},
    {"tier": "routine", "paths": ["docs/**"], "why": "documentation no check reads"}
  ]
}
```

`default` is a tier other than `routine` and defaults to `standard`. Each rule has exactly
`tier`, `paths` (a non-empty list of the repository globs `pr_class` already uses) and `why`.
`load_config` validates the key with the other repository keys, so a malformed policy is a
configuration error there exactly as any other key is.

## The function

`pr_class.audit_intensity(config, repository, paths) -> Intensity(tier, rule, path, reason)`.

- **Pure and deterministic.** It reads no file and runs no git. Its result depends only on
  the loaded configuration, the repository and the set of changed paths; their order makes
  no difference.
- **Per path.** The strictest matching rule wins. A path no rule matches takes the default.
- **`routine` holds only for docs.** It applies only to a path the class logic itself calls
  `docs`: on the docs allowlist and not a code-docs, CI, pin, test or classifier path.
  Anywhere else a routine rule is raised to the default, so a declared code-doc can never
  be routine.
- **Per PR.** The tier is the strictest over the paths. The decisive path is the first path at
  that tier in sort order, and the result names the rule that set it.
- **Size plays no part.** A three-line change to a declared contract or governance path
  outranks a 2000-line change confined to ordinary paths.
- **Fails closed upward.** A malformed policy or an empty change is `critical`. A repository
  that declares no `audit_intensity`, or is not in the file, is `standard`.
- **Independent of `mode` and `kill_switch`.** These govern what CI skips, which is not this
  function's concern.

The shipped file declares a policy for both opted-in repositories, Cursor-Governance and
l9-ci-core.

## Acceptance criteria

1. `audit_intensity` is optional per repository. With it absent, current behavior is
   byte-identical. The golden tests (`AuditIntensityIsInertTests`) compare the shipped file
   with and without the key across every existing reader:
   - `load_config` and `resolve_policy`;
   - `classify` outputs, notes and summary lines in every mode;
   - `pr_class_readers.coverage_findings`;
   - `shadow_mismatch.shadow_repositories`;
   - `pr_class_replay.policy_for`.
2. The function is pure and deterministic over (repo, changed paths) and returns one of the four
   tiers with the matched rule. It is tested with:
   - one positive case per tier;
   - a docs-only PR, which comes out `routine`;
   - a purity test (no git, no file read, order-insensitive);
   - the fail-closed cases.
3. A three-line change to a declared contract or governance path classifies above a 2000-line
   isolated change. The test builds both diffs in a real repository and takes the paths from
   `diff_entries`.
4. The existing pr-class tests pass unchanged, and the schema stays `l9.pr-classes/v1`.

## Decisions (lane-local)

- **The key is validated by `_policy` but kept out of the `Policy` dataclass.** `classify`
  and the other readers stay untouched.
- **Readers registry unchanged.** `.l9/pr-class-readers.json` and `tools/pr_class_readers.py`
  need no change: the registry covers `code_docs` entries, and the new key adds none.
- **`routine` is limited to docs paths.** "Isolated maintenance" such as lockfile bumps
  stays `standard` for now, because a pin change can move security exposure. Widening
  `routine` is a later policy change.
- **The shipped policies are a starting declaration.** Each tier's globs carry their `why`.
  Changing them is a configuration edit, not a code change.

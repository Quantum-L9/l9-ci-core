# NIGHTLY-SKIP-SAFE: make #685's nightly skip safe for advisories and external drift

Brief-Kind: builder. Campaign: cg-drain-12-16. Lane: NIGHTLY-SKIP-SAFE.
Repository: Quantum-L9/l9-ci-core. Stacked child of #685
(`claude/quirky-tesla-a4832m-nightly-reuse`).

## Founder direction (2026-12-18)

"yes put the #685 fix on a Core lane", answering this review finding on #685:

> the nightly can now skip for up to 7 days, so it can miss changes in
> dependencies, external tags or advisory databases. There's no input to force a
> full run, and the docs don't mention this trade-off.

## Facts

- #685 (§80) lets a nightly leg skip when a nightly run of the last 7 days
  passed the same consumer revision, tree, matrix leg and runner image, on a
  Core revision with the same tree.
- That key does not change when any of these change:
  - advisory databases (pip-audit/OSV, CodeQL query packs, gitleaks or
    GitGuardian rule sets);
  - floating external references (tags, `latest` images);
  - non-locked dependency resolution.
- #685 belongs to the Founder's compute-once session, whose operator ruled
  "don't remediate PRs". So this lane publishes a stacked child of #685 and
  never pushes to #685's branch.
- The stack is #680 → #679 → #681 → #682 → #683 → #684 → #685 → this lane.
  Core merges are on the Founder's hold.

## Scope

1. **Security and advisory legs never skip.** That covers every scanner,
   dependency-audit, CodeQL, secret-scan and SBOM leg. Only deterministic test
   and build legs may reuse a prior pass.
2. **Add drift to the skip key.** Where a leg's result depends on external
   data, the key gains:
   - the scanner image or tool digest;
   - the advisory or rule database version or date, when the tool reports one;
   - the resolved digest of any floating reference.

   When any of these is unknown, the leg does not skip (fail closed).
3. **Add a `workflow_dispatch` input `force_full`** (boolean, default false)
   that disables every skip for that run. Record it in the run's receipt.
4. **Docs:** add the trade-off and its mitigations to `docs/receipt-reuse.md`
   §80: which legs skip, the 7-day bound, the security exclusion, the drift key
   and `force_full`.
5. **Tests:**
   - A security leg never skips.
   - An unknown drift input prevents the skip.
   - `force_full` disables every skip.
   - A changed scanner digest prevents the skip.

## Boundaries

- Stay within the nightly-reuse code and docs that #685 touches, plus tests.
- No weakening of any existing check.
- Workflows never check out an unproven caller-chosen ref, and CodeQL actions
  must be clean.

## Acceptance

- No security, advisory or scanner nightly leg is ever skipped by reuse; a test
  proves it.
- An unknown or changed scanner digest, or advisory database version, prevents
  the skip; a test proves it.
- `workflow_dispatch` input `force_full` disables every skip, and the receipt
  records it; a test proves it.
- `docs/receipt-reuse.md` §80 documents the trade-off and all three
  mitigations.
- The PR is stacked on #685's head and CI is green, apart from failures
  inherited from the stack, which are named in the PR body.

## Implementation decisions (builder, recorded)

- **Leg class.** The decision reads `REUSE_LEG_CLASS`, an allow-list of `test`
  and `build`. Security classes are refused by name, and an empty or unknown
  class is refused too. A matrix id that names a scanner is refused whatever
  its class. The full-suite leg declares `test`.
- **A consumer suite that runs a scanner counts as a security leg.** The full
  suite runs the consumer's own `check` and `test`. When the tracked make
  surface at the tested revision names a scanner tool (pip-audit, osv-scanner,
  gitleaks, Semgrep, CodeQL, ...), the leg's verdict moves with that tool's
  database. That database's version is unknown before the tool runs, so the
  leg runs in full. These files are only read; no consumer code runs.
- **Drift key** (`drift.inputs`, compared whole against the source leg's key):
  - workflow-declared `REUSE_DRIFT_INPUTS` (`tool:`/`image:` as `sha256:`
    digests, `advisory-db:` versions, `ref:` commits; `unknown`, `latest` or a
    malformed value refuses);
  - the resolved commit of `Quantum-L9/.github@refs/heads/main`, the floating
    registry snapshot the verification action reads (bound to `run.py`
    `REGISTRY_URL`/`REGISTRY_REF` by a test);
  - `dependencies: locked`, which needs a lockfile for each root manifest and
    fully hashed `requirements*.txt`.

  A source key with no `drift`, which includes every key #685 wrote, never
  matches.
- **`force_full`** goes to the tool as `REUSE_FORCE_FULL`. Any value other than
  empty or `false` forces a full run. The decision and the leg's reuse key
  (`l9-core-reuse-key.json`, uploaded in the receipt artifact) record
  `force_full`, `leg_class` and `drift`. A forced run still resolves its drift,
  so it is a valid source for later runs.
- org-ci keys are unchanged: the new key fields come only from a nightly
  decision.

# JUDGE-FINGERPRINT — a moved CodeQL finding is not a new one

**State: BUILT.** Master ruling JUDGE-FINGERPRINT = A. The merge is held for
the owner. This spec rides in the same pull request as the build.

**Changed:** one step, `org-ci.yml` job `codeql`, step `Judge new CodeQL
results (blocking at error / high)` (`id: codeql_verdict`). Nothing else in
org CI changes. The promotion canary is re-rendered from it, because its
codeql legs inline the step.

## 0. The defect

The step keys each head result against the base on `(ruleId, path,
partialFingerprints.primaryLocationLineHash)`. CodeQL's line hash is computed
from the flagged line's text and its neighbourhood. When a pull request moves
code and rewrites the flagged line, the same finding gets a new hash, and the
step counts it as new. At error / high, a pull request that only refactors is
then blocked.

Evidence: Enrichment.Inference.Engine #488, run 46848574100, job
143347069653.

- Base `66f2b28e`, `auth.py:69`: `provided_hash = hashlib.sha256(api_key.encode()).hexdigest()`.
- Head `ab696327`, `auth.py:65`: `return hashlib.sha256(key.encode()).hexdigest()`.
- The rule, the path and the message are the same. The hash differs, so the
  step judged the finding new.

## 1. The two passes

**Pass 1 is the exact key, unchanged.** It uses `(ruleId, path,
primaryLocationLineHash)`, counted, as before. Every result pass 1 matches is
judged exactly as before.

**Pass 2 runs only over what pass 1 left unmatched**, on both sides. A head
result pairs one-to-one with a base result when all of these hold:

1. **The same rule, the same path, and the same normalised message.**
   Normalised means SARIF link markup stripped (`[text](n)` reads as `text`)
   and whitespace collapsed. This is the `message` the step already computes.
2. **Both carry a line hash and a message.** A result missing either one never
   enters pass 2.
3. **(a) The same shape.** The paired results have the same number of
   codeFlow steps (all `threadFlows[].locations` of all `codeFlows`, 0 when
   absent) and the same number of `relatedLocations` (0 when absent). A
   mismatch in either refuses the pairing.
4. **(b) The base line is gone.** The base result's flagged line text is read
   with `git show <base>:<path>` and stripped. It must not exist, stripped,
   on any line of the head file at that path. If it still does, the head
   result is a second finding, not a move, and the pairing is refused.
5. **Any doubt refuses the pairing**, and the result stays new:
   - a path that is not a plain relative one (absolute, a leading `-`, a
     `:`, or a `..` segment);
   - a base that is not a full revision;
   - `git show` failing;
   - a line outside the base file, or a blank base line;
   - an unreadable head file.

Pairing is deterministic: head results in the step's order, each taking the
first eligible base candidate in the base SARIF's order. A base result pairs
at most once.

**Everything still unmatched is new (fail closed).** That includes a result
moved to a different file, and a result without a fingerprint or a message.
These are judged exactly as before: annotated, and blocking at error / high.

## 2. Pass 2 is never silent

For every pairing:

- **A `::notice` annotation on the head line:**
  `::notice file=<head path>,line=<head line>,title=CodeQL <rule> moved::<rule>: <base path>:<base line> -> <head path>:<head line>, matched as moved, not judged new`
- **A job-summary table** after the step's existing lines:
  `Matched as moved (pass 2), not judged new: <n> result(s)`, then one row
  per pairing (rule, base location, head location).

When pass 2 pairs nothing, neither appears, and the step's output is byte for
byte what it was before.

## 3. Live on merge: the default path is byte-identical

The change reaches every consumer on merge (the org ruleset runs Core `main`).
So, for every result pass 1 matches, and for every run in which pass 2 pairs
nothing, these are unchanged:

- the exit status;
- the stdout annotations;
- the job summary.

`PassOneUnchangedTests` holds this. It runs the new step on eight fixtures
recorded from main's step at `d5c03e15` (`tests/fixtures/codeql-judge/pass1.json`)
and compares exit status, stdout and summary for equality. The fixtures cover:
same key elsewhere, new high, new medium, high by severity, a second copy,
no base, advisory, and all known.

## 4. What this gate no longer blocks (residual)

If in one PR a finding is fixed and a different finding of the same rule and
message appears in the same file, with the same number of codeFlow steps and
relatedLocations, and the fixed finding's line no longer exists in the head
file, pass 2 pairs them and the new finding is not blocked on the PR; the
nightly sink still records it on main.

Tightenings (a) and (b) narrow this case but do not remove it. The `::notice`
annotation and the summary table make every pairing visible on the pull
request.

## 4a. Proposed AGENTS.md §50 amendment (owner decision)

AGENTS.md §50 is an operator decision (record `docs/codeql-check.md`). It
defines a new result as one the base lacks by its exact `(rule, path,
primaryLocationLineHash)`. Pass 2 narrows that definition. Amending Core's
AGENTS.md is the owner's decision, so this pull request does **not** edit
AGENTS.md or `docs/codeql-check.md`. It is held for the owner because it
changes what §50 blocks. Codex's review thread on #414 (r4768850250) is left
open for the owner.

**Proposed append-only section**, verbatim, to be appended to AGENTS.md if the
owner approves:

> ## 60. A moved CodeQL finding is not a new one (2026-12-02) — amends §50 — campaign ci-core-analyze-01 JUDGE-FINGERPRINT
>
> Spec: `docs/campaigns/ci-core-analyze-01/lanes/JUDGE-FINGERPRINT.md`.
> Evidence: Enrichment.Inference.Engine #488 (run 46848574100).
>
> - **§50 "Only new results", as amended.** A head result is first matched
>   against the base by its exact `(rule, path, primaryLocationLineHash)`,
>   counted, as before (pass 1). Only what pass 1 leaves unmatched, on both
>   sides, enters pass 2. There a head result pairs one-to-one with a base
>   result when all of these hold:
>   - the same rule, the same path and the same normalised message (link
>     markup stripped, whitespace collapsed);
>   - both carry a line hash and a message;
>   - the same number of codeFlow steps and of relatedLocations;
>   - the base result's flagged line text no longer exists in the head file.
>
>   A paired result is not new. Every other unmatched result is new and is
>   judged as §50 says: a result moved to another file, one without a hash or
>   message, and any doubt.
> - **Never silent.** Every pairing is a `::notice` on the head line ("matched
>   as moved, not judged new") and a row in the job summary.
> - **Unchanged.** Where pass 2 pairs nothing, the check's exit status,
>   annotations and summary are byte for byte §50's
>   (`PassOneUnchangedTests`).
> - **Residual.** If in one PR a finding is fixed and a different finding of
>   the same rule and message appears in the same file, with the same number
>   of codeFlow steps and relatedLocations, and the fixed finding's line no
>   longer exists in the head file, pass 2 pairs them and the new finding is
>   not blocked on the PR; the nightly sink still records it on main.
>
> Tests: `tests/workflows/test_org_ci_codeql_job.py` (`MovedResultTests`,
> `PassOneUnchangedTests`).

The section number is the next free one on main when the owner applies it. §59
is the highest on main at the time of writing (`d5c03e15` and later), so it is
§60 if nothing lands first.

**Proposed note for `docs/codeql-check.md`**, to be appended to "Mechanism
(verified)" after the "Only new results" bullet:

> - **Moved results (2026-12-02, AGENTS.md §60, amends this bullet).** A
>   result whose code moved and whose line was rewritten gets a new line hash.
>   A second pass, over what the exact key left unmatched, pairs it one-to-one
>   with the base result of the same rule, path and message, when the codeFlow
>   and relatedLocations counts agree and the base line no longer exists in
>   the head file. A paired result is not new, and is reported as a
>   `::notice`. Residual: a fixed finding and a different new finding of the
>   same rule and message in the same file can pair. The nightly sink still
>   records the new one on main.
>   Spec: `docs/campaigns/ci-core-analyze-01/lanes/JUDGE-FINGERPRINT.md`.

## 5. Tests

All in `tests/workflows/test_org_ci_codeql_job.py`. The verdict step runs
against a real git base commit, so check (b) reads a real file.

| Case | Test | Expected |
|---|---|---|
| The #488 shape | `test_the_488_shape_is_matched_as_moved_not_new` | passes, `::notice` and summary row |
| The same rule, same file, original line still present | `test_the_original_line_still_present_is_a_new_finding` | new, blocks |
| A move to another file | `test_a_move_to_another_file_is_new` | new |
| No fingerprint on either side | `test_a_result_without_a_fingerprint_is_new` | new |
| A different message | `test_a_different_message_is_new` | new |
| A codeFlow or relatedLocations mismatch | `test_a_codeflow_or_related_location_mismatch_is_new` | new |
| Equal counts | `test_matching_codeflow_and_related_counts_still_pair` | paired |
| One-to-one | `test_pairing_is_one_to_one` | one notice, one new |
| An unreadable or non-plain base path or line | `test_an_unreadable_base_line_refuses_the_pairing` | new |
| No movement: main's outputs | `test_recorded_outputs_are_unchanged` | byte-identical |

## Write paths

- `.github/workflows/org-ci.yml`: the `codeql_verdict` step only.
- `.github/workflows/promotion-canary.yml`: re-rendered (`tools/promotion_canary.py render`; `test_promotion_canary` fails on a stale render).
- `tests/workflows/test_org_ci_codeql_job.py`: the tests above.
- `tests/fixtures/codeql-judge/pass1.json`: the recorded pass-1 outputs.
- `tests/tools/test_advance_core_action_pins.py`: the canary's SDK-pin mirror line anchor moves with the render (3646 → 3739). The line content and the assertions are unchanged.
- This spec.

## Non-goals

- No edit to AGENTS.md or `docs/codeql-check.md` in this pull request (section 4a: owner decision).

- No change to pass 1, to the blocking threshold, or to what counts as error / high.
- No change to the CI-CLASS steps (#410), the nightly sink, or any other job.
- No pairing across files, and no pairing on a hash or message alone.

# Lane DOC-CLASS, part 2: the shadow counter (l9-ci-core #421)

Campaign `cg-drain-12-16`. This is the follow-up the CTO ANSWER DOC-CLASS asked
for. Part 1 is #673, the classifier fix; its evidence and the classification
of all 26 mismatches are in `docs/campaigns/cg-drain-12-16/lanes/DOC-CLASS.md`
on that PR.

## CTO ANSWER, as recorded

- (a) **Approved.** Restart the exit clock at the rules revision being
  measured. New rules cannot be measured against mismatches that the old rules
  caused.
- (c) **Approved.** A §76 receipt-reuse skip is a valid non-run, and it must
  not count as a mismatch.
- (b) **Rejected.** Excluding failures that are also red at base would hide
  real classification errors.
- Write access is granted to `tools/shadow_mismatch.py` and
  `tests/tools/test_shadow_mismatch.py`, for (a) and (c) only. Each change
  carries regression tests. The exemption stays in shadow mode.

## (a) The exit clock restarts at the rules being measured

- **The class step logs its rules.** `tools/pr_class.py` `rules_digest(policy)`
  is a sha256 of the classifier's own source plus the repository's
  class-relevant policy (`docs_allowlist`, `code_docs`, `test_roots`). `mode`
  is left out, because it decides what a class does, not which class a diff
  is. The digest is the `rules` output, and it is the last field of the
  `CI-CLASS <job>:` line.
- **Each record keeps its run's rules.** `judge_run` records the digest that
  every job's class line agrees on, under the compact key `g`. A run before
  this change, or one whose jobs disagree, records `""`.
- **`retire` sets other rules apart.** Before every fold, a `clean`,
  `mismatch` or `unknown` record classed under rules other than those now in
  force (`current_rules`, read from Core's checkout) becomes `prior_rules`.
  Its reasons name both digests. A folded aggregate built under other rules
  has its counted verdicts moved to `prior_rules`, and its clean pull
  requests and window cleared. Nothing is deleted: the issue table has a
  Prior rules column. The exit criterion counts only the measured rules.
- **Effect on #421.** At the first scan after this change, no recorded run
  carries a digest. Every earlier count, including the 26 folded mismatches
  and the 1 unknown, moves to Prior rules, and the 48 h / 10-PR clock starts
  from the first run classed under the rules then in force. If #673 merges
  after this change, its classifier change restarts the clock again, which is
  intended: #673's rules are the ones being measured.
- **Consumer pins.** A consumer whose pinned Core lags main is classed under
  the pinned rules. Its runs stay Prior rules until its pin reaches the rules
  being measured. Those runs were not classed by the measured rules, so they
  are not evidence for them.

## (c) A §76 receipt reuse is a valid non-run

`analyze` prints
`Repository verification: reused (run N passed this exact tree; receipt sha256:…)`
only when the reuse step proved its source and verification was skipped
(org-ci "Enforce repository verification"). The counter now reads that line
as verification satisfied: no finding and no unknown. Several cases do not
qualify:

- a reuse claim without that proof shape;
- the echoed script line;
- a run whose log has neither a verification result nor that line.

Those stay unknown, and a failed job is still a mismatch. Run 49956471068,
the one unknown on #421, is this case.

## Tests

- `tests/tools/test_shadow_mismatch.py` `RulesClockTests` (a): the class
  line carries the digest; the digest follows policy, not mode; other-rules
  records and aggregates are set apart and not deleted; evidence under the
  measured rules stays measured; no `rules` means nothing is retired; only
  counted verdicts are retired; the issue renders Prior rules and keeps the
  digest; a full scan over a previous issue restarts the clock.
- `ReceiptReuseTests` (c): a reuse is clean; no line is still unknown; a
  claim without proof is not a reuse; a reuse never hides a failed job.
- Targeted: every suite that imports `pr_class` or `shadow_mismatch`: 532
  passed, 1 skipped (no `bandit` on PATH). Full suite: NOT RUN (gate).

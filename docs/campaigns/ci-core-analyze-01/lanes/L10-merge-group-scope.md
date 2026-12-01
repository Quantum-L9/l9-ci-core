# L10 — expense judge resolves a squash or rebase merge queue (HELD)

**State: HELD. This is a design only, not dispatched.** The source is the
memory master's merge-queue readiness audit of Cursor-Governance, relayed by
the master at 2026-12-01T18:29Z and verified read-only by this CTO against
Core `main` `f1962f4`.

## Finding (verified: TRUE on the code path)

1. `org-ci.yml` maps the native `merge_group` event to event class `merge`
   (`.github/workflows/org-ci.yml:1800-1804`: `"merge_group": ("merge", "merge")`).
   The step "Judge pull-request test expense" (`:1946-1980`) passes that class
   to the judge as `GH_EVENT`.
2. `tools/pr_expense_guard.py` puts `merge` in `PR_EVENTS` (`:49`).
   `resolve_scope` (`:3820-3835`) requires both `HEAD^1` and `HEAD^2` for every
   PR event and diffs `HEAD^1..HEAD^2`.
3. Without `HEAD^2`, the scope is unresolved. `judge` (`:216-221`) then returns
   `PR_SCOPE_UNKNOWN`, which is not in `_PASSING` (`:55`), so the required
   check (`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`)
   exits 1.
4. Inference, not verified here: a merge queue whose method is SQUASH or REBASE
   builds a non-merge commit with one parent, so every entry fails. A MERGE-method
   queue builds a merge commit and resolves.
5. Side note: in a MERGE queue with several entries, `HEAD^1` is the previous
   group commit, not the target branch tip. The diff is still resolvable, but
   it is not exactly the PR's own change.

Operator-side mitigation already recommended: queue method MERGE.

## Design (held)

- Branch on the native event and the event class together. For `merge_group`,
  the judge diffs `github.event.merge_group.base_sha..head_sha`. Both values
  are already exported as `MERGE_GROUP_BASE` and `MERGE_GROUP_HEAD` elsewhere
  in `org-ci.yml` (`:194-195`, `:552-553`), so this works for every queue
  method and needs no second parent.
- A missing, malformed or locally absent base fails closed, exactly as today
  (`PR_SCOPE_UNKNOWN`). The judge never substitutes `.` or `tests/`.
- `pull_request` keeps `HEAD^1..HEAD^2`, the merge ref GitHub synthesizes.

## Paths (when released)

- `tools/pr_expense_guard.py` (`resolve_scope`, `main`'s env read).
- `.github/workflows/org-ci.yml`, judge step env only: `MERGE_GROUP_BASE`.
- `tests/tools/`.
- This takes effect for consumers only through a §16 pin advance, like L2.

## Tests first (auditor)

1. A merge_group single-parent HEAD with a valid base resolves to `base..HEAD`.
2. A merge_group whose base is missing or not local gives `PR_SCOPE_UNKNOWN`.
3. A merge_group merge-commit HEAD gives the same verdict as before.
4. pull_request is unchanged.
5. Verdicts for the recorded baselines are byte-identical.

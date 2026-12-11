LANE TASK — FND-L8 · Settings-as-code correction (Cursor-Governance regression) and recurrence guard
CTO: session_017xwbxxRetfs6tkPoyirMe6 · campaign foundation-12-10 · operator-launched session.
Lane repositories (push): Quantum-L9/.github (declaration), Quantum-L9/l9-ci-core (applier engine tools/l9_settings). Read-only: Cursor-Governance, l9-repo-template (.github/workflows/settings-apply.yml).
First commit of the .github PR: docs/campaigns/foundation-12-10/lanes/FND-L8.md = this task block verbatim.

FACTS (CTO, 2026-12-11; verify)
- .github settings/repos/Cursor-Governance.yml was populated from live state at 2026-11-20 and never refreshed.
- Cursor-Governance's merge queue is a governed fact: Cursor-Governance ops/config/merge-queue.json lists Quantum-L9/Cursor-Governance main (and .github main); CANONICAL_LAW §6.2.17.
- settings-apply (l9-repo-template run 48732281055, schedule, 2026-12-11T06:56Z, success) and live ruleset main-protection updated_at 2026-12-11T06:57:12Z: live main-protection now equals the stale declaration and carries no merge_queue rule. Inference to confirm from the run's plan output: the applier overwrote post-11-20 live changes (merge queue, possibly more) with the stale file. Runs 12-08..12-10 failed; 12-10 dispatch succeeded.
- .github's own repo ruleset "merge-que" (29021788) is disabled while merge-queue.json lists .github main; .github has no settings/repos file.
- URGENT (CTO-verified 19:31Z): Cursor-Governance is now PUBLIC (operator change ~19:02Z), the declaration says visibility: private, and settings-apply's schedule (cron "41 6 * * *", 06:41Z ≈ 01:41 EST) APPLIES (dry_run false on schedule). Unguarded, the next scheduled run will flip Cursor-Governance back to private and keep the merge queue removed.

SCOPE
0. FIRST, before 00:30 EST (05:30Z): confirm from the declaration and the settings-apply schedule whether the next scheduled run will re-apply the stale Cursor-Governance.yml (visibility private, merge queue removed). If it will, write CTO-BLOCKER with the exact single-step operator guard that prevents it (for example disabling that workflow's schedule, or narrowing the run to exclude Cursor-Governance), naming the repository, workflow and exact action. You never perform the guard yourself.
1. Root cause (first CTO-STATUS): from run logs/plan and ruleset history, list every live setting the 06:56Z apply changed, with before/after. Name the intended state for each from governed sources (merge-queue.json, CANONICAL_LAW, operator decisions), never from preference.
2. .github PR: correct settings/repos/Cursor-Governance.yml to the intended state (set visibility to the live public value the operator chose; restore merge_queue on main-protection with the parameters the governed sources fix; anything undetermined stays UNKNOWN, never guessed); refresh observed.at; ops/validate-settings.py and make validate pass. If .github itself should be declared, raise it as CTO-QUESTION with the evidence (merge-que disabled vs merge-queue.json).
3. l9-ci-core PR (recurrence guard). l9-ci-core belongs to the CORE/CI CTO: its merge is that CTO's, and the master CTO coordinates; record that coordination note in the PR. The guard: the applier must fail closed instead of writing when a managed live ruleset/setting changed after the declaration's observed.at and differs from the declaration (drift = report + refuse that repository, never overwrite). dry_run plan prints the drift. Tests: stale-declaration overwrite is refused; matching declaration applies; UNKNOWN never written. No weakening of the applier's existing protections.
4. Restoration plan: exact steps for the operator to bring live Cursor-Governance back (settings-apply workflow_dispatch, dry_run=true first, plan must show only the intended delta, then dry_run=false), written into FND-L8.md. You never run a non-dry apply.

DEPENDENCIES: all steps start immediately. The .github PR and l9-ci-core PR are independent; the restore runs after the .github declaration merges (Founder).

ACCEPTANCE: root-cause table with evidence; declaration diff limited to Cursor-Governance.yml + FND-L8.md; validator green; Core guard tests fail on current Core main and pass with the fix; both PRs CI green; restore plan exact.

PUBLICATION: one PR per repository via PR_REMEDIATE=0 make pr (l9 pr from each checkout).
PROHIBITED: any live settings mutation, workflow dispatch with dry_run=false, ruleset API writes, bypass-actor changes, relaxing required checks, editing l9-repo-template, merging.

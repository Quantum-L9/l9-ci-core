# L7-CORE-RELEASE-REF — release runner's phases clone carries the default branch

Brief-SHA256: UNKNOWN (inline ASSIGN)

Lane repositories: `Quantum-L9/l9-ci-core` (base `main` @ `7a5f8e8`);
`Quantum-L9/l9-repo-template` (engine pin only, second PR after the Core merge).
Authority: `l9.projection/coding-agent-execution@1`, bundle `acbd296b0714`,
`Quantum-L9/.github` @ `55eb7aad` (ADMITTED_AND_CURRENT).

## Root cause (Core `main` @ `7a5f8e8`)

`.github/workflows/release-runner.yml:201-202` (step `id: target`) fetches the
default branch into `FETCH_HEAD` only and detaches:

```
git -c protocol.version=2 fetch --quiet --no-tags origin "refs/heads/${BRANCH}"
git checkout --quiet --detach FETCH_HEAD
```

`tools/l9_release/gitops.py:107` `clean_clone` builds the phases clone from
that checkout with `git clone --no-local`, which copies `refs/heads/*` only. The
target has no `refs/heads/main`, so the phases clone has no `origin/main`.

CEG `tests/contracts/test_domain_spec_schema_ledger_history.py::test_published_ledger_entries_are_unchanged`
(CEG `c01fd557`, reproduced by CTO-CEG-EIE-GATE) resolves `origin/main`. When
that fails it runs `git fetch origin main`, which also fails ("couldn't find
remote ref main") because origin is the target checkout. So it fails closed.

Classification (rule 95): **product defect in Core**. The release engine's
layout drops a ref that ordinary clones carry. The CEG test is correct and is
not modified.

Reproduced in Core:
`TargetCheckoutBranchRefTests::test_phases_clone_resolves_the_default_branch`
fails at base `7a5f8e8` (`git rev-parse --verify origin/main^{commit}` exits
128 in the phases clone) and passes with the fix.

## Fix (the smaller of the two allowed)

After the detach, the step records the default branch as a local branch:
`git update-ref "refs/heads/${BRANCH}" HEAD` (4 lines including the comment).

Rejected alternatives:

- **Fetch into `refs/heads/${BRANCH}`.** The repository is created with
  `git init`, and its unborn current branch can be `${BRANCH}`. git refuses to
  fetch into a non-bare repository's current branch, and working around that
  adds flags (`--update-head-ok`).
- **Change `clean_clone`.** It would have to invent an `origin/<branch>` ref
  that its source does not have.

The fix leaves `clean_clone`'s guarantee untouched: a `--no-local` copy, so
build residue never reaches the source. The ref equals the commit being built,
which is the same ref an ordinary clone of the default branch carries.

## Test

`tests/workflows/test_release_runner_workflow.py`
`TargetCheckoutBranchRefTests` runs the `target` step's script verbatim with
bash. A local bare repository stands in for github.com through
`url.<file uri>.insteadOf=https://github.com/`. The test then calls
`gitops.clean_clone` and asserts that `origin/main` resolves to the built commit
in the phases clone, and that HEAD is that commit.

`tests/workflows` + `tests/release_engine`: 1289 passed, 1 skipped.

## Then: l9-repo-template

The engine pin moves `8c785c12` → the merged Core sha. Only the pin lines
change.

## Decisions, escalations and Foundation semantics

- **Resolved without escalation:** the fix location (the runner step, not
  `clean_clone`), on the evidence above. The CEG test stays unchanged per the
  brief's NON-GOALS.
- **Escalations:** none.
- **Foundation:** L9-VALIDATION-001 / L9-CORRECTNESS-001. The consumer's
  fail-closed check is satisfied by supplying the ref it needs. It is not
  relaxed, and no synthetic ref is invented.
- **Semantic gaps:** none.

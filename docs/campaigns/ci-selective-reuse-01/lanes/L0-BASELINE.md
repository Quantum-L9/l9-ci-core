# L0: baseline

Status: tool built; first live baseline taken 2026-12-20. Read-only.

`tools/ci_execution_report.py` reads completed Actions runs and their jobs for
a repository and a window of days. It reports cost per workflow and event, job
minutes in failed runs by first failing job and step, re-attempts, head commits
per pull request, and pull-request heads on which more than one step ran the
tests. It measures executions. It does not say which repeated run was
avoidable: a promotion-canary leg and Core's own Analyze both run a
verification contract on one head, by design.

    python3 tools/ci_execution_report.py --gh --repository Quantum-L9/Cursor-Governance --days 2

The first live run stopped at 1,000 of 2,078 runs: GitHub lists at most 1,000
runs for one query. The tool now halves a range until each half fits, and the
figures below are from the corrected run. Every run's jobs were read (0 unread).

## Cursor-Governance, 2 days to 2026-12-20

2,077 completed runs, 8,538 job minutes.

| Workflow | Event | Runs | Median wall (min) | Job minutes |
|---|---|---|---|---|
| Organization CI (Core) | pull_request | 146 | 23.35 | 3,422 |
| L9 Lint and Test | pull_request | 164 | 19.39 | 3,040 |
| L9 Lint and Test | push | 39 | 15.67 | 506 |
| Organization CI (Core) | merge_group | 15 | 23.92 | 325 |
| Memory Cross-Repo Proof | pull_request | 165 | 1.62 | 244 |
| governance-self-check | pull_request | 164 | 1.70 | 225 |

- **The two test surfaces are 76 percent of the cost.** Organization CI and
  L9 Lint and Test on pull requests are 6,462 of 8,538 job minutes.
- **The suite ran twice on 136 of 168 pull-request heads.** 133 of them are
  `L9 Lint and Test / Test Suite / make test-fast` beside `Analyze (central
  Core) / Run repository verification contract`. The second execution cost
  1,949 step minutes in two days, 23 percent of everything the repository ran.
- **Revisions, not re-runs, drive the volume.** 49 pull requests had 168 heads
  (median 3, most 12). Only 16 runs were a second attempt of the same commit.
  Evidence that carries from one head to the next is where the saving is.
- **Failures were a small share here.** 68 failed runs used 934 job minutes
  (11 percent). The two largest: `Test Suite / make test-fast` 16 runs, 335
  minutes; `Analyze / Enforce repository verification` 10 runs, 361 minutes.
- **The merge group failed 9 of 15 runs.** Not diagnosed here.

## l9-ci-core, 3 days to 2026-12-20

849 completed runs, 6,911 job minutes.

| Workflow | Event | Runs | Median wall (min) | Job minutes |
|---|---|---|---|---|
| Promotion canary (Core) | pull_request | 99 | 0.30 | 4,670 |
| Core Phase 1 self-validation | pull_request | 79 | 6.22 | 645 |
| Nightly full suite (Core) | schedule | 3 | 36.53 | 423 |
| Organization CI (Core) | pull_request | 81 | 3.37 | 396 |
| Nightly findings sink (Core) | schedule | 3 | 12.47 | 350 |

- **Failed runs used 61 percent of the cost.** 68 failed runs, 4,244 of 6,911
  job minutes. 17 promotion-canary failures alone used 2,750 minutes; each
  failed at one consumer leg's `Enforce repository verification` and discarded
  every other leg's result.
- **The promotion canary is 68 percent of Core's cost** (4,670 minutes), and
  22 of its 99 runs failed.
- **Core's own contract ran twice on 77 of 80 heads**: `Core Phase 1
  self-validation / Repository contract / make test` beside `Analyze (central
  Core)`.
- 25 pull requests had 80 heads (median 3, most 7). 4 re-attempts.
- All three nightly full-suite runs and all three nightly sink runs failed. Not
  diagnosed here.

## What the baseline says about the plan

| Plan assumption | Evidence |
|---|---|
| Duplicate test execution is material in Cursor-Governance | Confirmed: 23 percent of all job minutes |
| Analyze fails often and late | Not in Cursor-Governance (10 of 146). Yes in Core's canary and merge group |
| Reuse across revisions matters more than across re-attempts | Confirmed in both: median 3 heads per pull request, re-attempts under 1 percent of runs |
| The canary is a first-order target | New: it is the largest cost in Core and loses whole runs to one leg |

## Not measured yet

- Scenario splits (docs, code, mixed, dependency change): they need the scope
  record and the receipt of each run, not only its jobs.
- The other 15 repositories, and a 14-day window.
- Reuse rate: the reuse decision file is not uploaded. It sits beside the
  receipt in `RUNNER_TEMP`; adding it to the receipt artifact is held for L3,
  because `tools/receipt_reuse.py` verifies that artifact's contents.

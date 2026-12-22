# P2 L-D: what each scenario runs, reuses and leaves unresolved

Campaign CI-SELECTIVE-REUSE-01, phase P2-REUSE-ACTIVATION. Measured on
2026-12-22 from Actions jobs and receipts. "The required check" is
`.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`; it is not
enforced on any repository today (lane P2-LK).

**Nothing is reused in any scenario yet.** Phase 2 has removed duplicate work
and added no reuse. The reuse lanes (L-E, L-F, L-G, L-H) wait on their gates.

## Scenarios

Job minutes are Core's unless the row names another repository. "Contract" is
`make setup`, `make validate`, `make check`.

| Scenario | Evidence (head) | Executed | Reused | Unresolved |
|---|---|---|---|---|
| Docs only | #732 (`27732e11`), 11.7 min | contract, scanners, CodeQL, both test lanes | none | a docs change still runs every Core test |
| Python tests | #737 (`9dfabef5`), 15.8 min | the same | none | selection not on |
| Shared library | #730 (`2c5949ba`), 15.6 min | the same | none | selection not on |
| Workflow | #734 (`2b34caf3`), 16.0 min | the same; contract once | none | selection not on (L-C) |
| Dependency | #726 (`1afab725`), 12.9 min | the same, and supply chain | none | none |
| Governance contract | none in the window | | | no head measured |
| TypeScript | l9-meta-injector #265, against `0b419ff3` before | `smoke` once; the second type check and Vitest run are gone (2.9 min) | none | the required check does not run there until the L-K record is applied |
| Default-branch push | `e0d4c9b3`, 16.6 min | everything again, contract included (run 51112371250) | none | §78 lets a push reuse its pull request; it did not here, cause not established |
| Merge group | Core has no merge group runs. `.github` 50646395897 (2026-12-20) | the required check, in full | never, by law | none |
| Nightly full suite | 51031810112, 28 legs | 28 legs in full | 0 | cause below |
| Release | 51044198737 | | | not in l9-ci-core and not readable from this session; the 3,470 s figure is not re-verified |

## Before and after, by lane

| Lane | Measured effect |
|---|---|
| L-A, #734 | `Lint and Type Check` (0.3 min) and gitleaks and pip-audit in `Security scan` (0.2 min) no longer repeat. About half a job-minute a head |
| L-B, #737 | The four files take 22.9 s hosted, against 45 to 62 s on four other heads that day. They are about a fifth of the 207 to 298 s test phase, so the job's own time stays inside runner variance |
| L-C, #740 | No effect yet: nothing passes the flag |
| L-I, l9-ci-sdk #215 | One run of the self-validation job per head instead of two (75 of the last 77 branch pushes also had a pull-request run) |
| L-I, l9-meta-injector #265 | 2.9 job-minutes a head |

**Corrections to the plan's baseline.**

- "46 of 46 heads run the make contract twice (194 min)" counts
  `Repository contract` as a duplicate. Most of that job is `make test`, which
  nothing else runs on a pull request. The real duplicate is the lint and
  contract steps above.
- "Four files = 217 s" is a local figure with commit signing on. Signing was
  about three quarters of it. Hosted, they took 45 to 62 s.

## Why the nightly never reuses (evidence for L-F)

Read from the `reason=` line of all 28 legs. Runs 51031810112 and 50778413742
give the same split.

| Legs | Reason the leg gives |
|---|---|
| 16 | An external input is unknown (AGENTS.md §81). Most often a requirements file is not hash-pinned, or a manifest has no lockfile. Some name a scanner in the make surface or an npm audit |
| 12 | No nightly of the last 7 days proves this leg |

The hypothesis for L-F was that Core's tree, which moves daily, is the only
blocker. It can be the blocker for 12 legs at most. The other 16 refuse before
any key is compared, so a narrower Core key does not reach them. `drift` is
`null` in exactly those 16 keys, and a key without it is never a source.

Several of the 16 name files the leg does not install, such as archived skills
and test fixtures. Whether to stop reading those is part of L-F.

## Shadow assurance (evidence for L-J, nothing changed)

From the decisions published by 51031810112 and 51014977326: 57 subjects.

| Finding | Result |
|---|---|
| C1, `unknownCategory` | Confirmed. In 0 of 399 control results (each decision is published twice). Only `unknowns[].category` carries it, so `tools/nightly_shadow.py` reports missing evidence as inconclusive |
| C2, SDK pin | Confirmed. l9-ci 2.2.0 by hand in both shadow jobs; no binding. v2.4.0 was released on 2026-12-16, and 2.5.0 is on the SDK's main |
| C3, no pass | Confirmed. 0 pass in 57. `L9.CI.LINT` and `L9.CI.TRANSPORT_PACKET` have no evidence in either run |
| C4, pull-request shadow | Confirmed. 0 runs; dispatch only |

For C3, joining both evidence sets still covers 5 of the 7 mandatory controls.
Two profiles that name only satisfiable controls would drop lint and
transport packet, which lowers the bar. That needs the founder's decision.

## Findings for their owners, not fixed here

- **Nightly red:** 7 of 28 legs on 2026-12-22. Every scheduled run from
  2026-12-16 to 2026-12-22 failed. Cursor-Governance, l9-meta-injector, SEO-Bot (receipt incomplete);
  Website-Bot, l9-deploy, l9-ci-debt-resolver (test phase failed);
  Quantum-Website-Cursor (no contract).
- **Control plane attestation** failed on `e0d4c9b3` (run 51112371251).
- `tools/receipt_reuse.py` still says a push "verifies the whole suite". Under
  TEST-NIGHTLY it runs no test phase. L-F touches that file.

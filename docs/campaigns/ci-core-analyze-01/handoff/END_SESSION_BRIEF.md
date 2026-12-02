# ci-core-analyze-01: end-session brief and full handoff (2026-12-01)

Written by the repository CTO for Quantum-L9/l9-ci-core, session
`session_013kCcgMJhgAbGdAQ3qtoDwH`. It reported to master CTO
`session_013kCcgLQDJ5e32dDYgTPMLB` in campaign LAST-MILE-MATCHING-2026-11-30.
The operator ordered the swarm wound down at 23:37Z with no new assignments,
and with the handoff kept in git because memory is down.

A cold CTO needs only this file, the pack beside it (`../START_HERE.md`,
`../DECISIONS.md`, `../EVIDENCE.md`, `../LANE_MATRIX.md`, `../lanes/`), and
GitHub. No memory write was made or relied on.

## 1. Goal and outcome

The goal was for Core's central analysis to judge consumers correctly and
cheaply, and for internal pins to stop needing hand-made multi-PR advances.
Rules for every change:

- no weakened gate;
- no waiver allowlist;
- unknown inputs fail closed.

What landed is in section 2 and what did not is in section 4. Merge shas are
the squash commits on `main`.

## 2. What landed

### Quantum-L9/l9-ci-core

| PR | Lane | Merge sha | What |
|---|---|---|---|
| #379 | pack | `70200aa6ab758999bc1f535cc47ac3c5d2684a7b` | Campaign pack |
| #381 | L1 | `626a7440d465ef5b04667b366049f5d437ca05fa` | Budgeted full suite (`pr_test_budget_seconds`, BUDGETED_FULL) |
| #382, #383, #385, #388, #389, #391, #394, #396 | pack | `63eda1b9…`, `3ca063f6…`, `f08b4ba4…`, `54c268e5…`, `7855b3a5…`, `e7099a4b…`, `e0b2abe5…`, `11f22a7e…` | Decisions, findings, lane specs |
| #384 | L2 | `f1962f4bc55bf1f3c4d8a14f03f04e7ef4a9ea8e` | §16 pins 7657bbf → 626a744 |
| #390 | L4 | `d4018c3a90ee5ad7583fd42b6a58a222e43885a2` | Sink: bound the issue body; log GitHub's 422 refusal |
| #392 | L7 | `caa75831b6ae22eaa97ffcf0d8c7a6cd2771bb3d` | Constellation.Gate admitted as a deep nightly entry point |
| #393 | L5a | `4a3f26d1d36bfda42903465e680be0e2b51516f4` | Sink judges tracked files only; per-category drop counts |
| #395 | L9a | `cf7b7ebac07f9bc26e73123e27ddc8cebb898858` | SDK default 7de738e9 (inert until L9b) |
| #397 | L11 | `1640a6094cf62a45050c6b2a4d56a7a206de3444` | render-publication accepts gate-result 1.0.0 and 1.1.0 (F11) |
| #398 | L9b | `01a053cf8149d61e8e96060cf1ad257075765f0d` | §16 pins 626a744 → cf7b7eb; scan fallback 7de738e9; consumers on SDK 7de738e9 |
| #400 | PIN-1 | `d10967bc8e88d502958f231d882963975656fd9b` | `.l9/sdk-compatibility.yaml` is the only hand-written SDK revision; `tools/render_sdk_pins.py --check` in self-CI |
| #401, #402, #405 | CI-CLASS | `1ff4d45a68c4ecf69eddd84779a61f94635c9a06`, `ed2797858fee8f8cbc60295d0ab38bd12b039b84`, `a599c1b5fb6bd376d267dcf4ea1f35b58b59b63e` | CI-CLASS spec, revisions 1–3 (spec only) |
| #404 | SDK-ADVANCE-1 step 1 | `75d1c8d890d68063d7d29ecfd103d3ed7b73a95a` | SDK e460ae52 added to `supported`; default unchanged |
| #403 | PIN-2a | `af950848cce38bf6b129cbad0ee107897f466340` | Org checkers accept `$/.github/actions/<name>` (zero usages) |

### Quantum-L9/l9-ci-sdk

| PR | Lane | Merge sha | What |
|---|---|---|---|
| #149 | L8a | `7de738e9d33193f2ca72bbd6f8de4d1b92f5011c` | Four routing/transport rules narrowed by code shape (in-process test clients) |
| #150 | L8b | `79963fb4f4d2db47455cf410f7cda622d32cddff` | Restores the three raw-dict `ok:` cases deferred by the M5 exception |
| #153 | SDK ROUTING-2 | `e9407b71054eca7d2c1c2fdef9e63e6dbf268a02` | gateclient-bypass-execute exempts a provable TestClient/ASGI receiver; hardcoded-peer-node-url exempts an `assert` comparand |
| #152 | SDK rule case 1 | `e460ae520fb4a1d96bc50a08a79e680d9ed568fc` | `hardcoded-credential` ignores `secrets.`/`vars.` UPPER_SNAKE references (republish of #151, closed for gitleaks history) |

### Consumer outcome

- After L9b, the first org-ci runs succeeded on CEG, EIE, Constellation.Gate and Cursor-Governance. All four ran with CORE_SHA `01a053cf` and actions from `cf7b7eba`.
- org-ci provisions no SDK and runs no Semgrep. SDK 7de738e9 reaches consumers only through the nightly central scan and the sink.
- EIE acceptance re-scan, run read-only at EIE main `717a1a08fc271ee1a549564b571051045fc7fdec` with SDK `e9407b71`: 24 → 11 blocking findings. All 13 accepted candidates are gone. What remains is the 4 TRUE hardcoded-credential findings, which EIE fixes in code, and the 7 refused findings (section 4).
- CEG acceptance re-scan (lane l-semgrep-ceg): CEG main `73bce660` dropped from 31 to 2 blocking findings. Both are the L6-held hits (section 4).

## 3. Open PRs at hand-off

| PR | 40-char head | CI | Audit | Next step |
|---|---|---|---|---|
| l9-ci-core#399 (PIN-2 spike, DO NOT MERGE) | `2c94b520ebd1dc903b91ff6bf8c2b7c455affb7b` | red by design | n/a | CLOSED 2026-12-01 with a comment pointing here (findings: sections 5 and 7). |
| l9-ci-core#386 (dependabot: coverage 7.17.3 → 7.17.5) | `d526589334328dfefc6d505dda7ed8ba12eb2ae6` | 25 success, 25 skipped, 1 neutral (CodeQL) | not triaged | Triage as a dependency PR. Not part of this campaign. |

Not open:

- dependabot #387 was closed by its author at 23:17:15Z without merging.
- #406 (a duplicate of the PIN-2a tests) was closed as superseded by #403.
- l9-ci-sdk#151 was closed as superseded by #152.

## 4. What did not land

- **L6** (central waivers): HELD by D9. Two `l9.routing.hardcoded-peer-node-url` hits remain in CEG at `tests/e2e/constellation_odoo/scripts/odoo_driver.py:551` and `tests/unit/test_shell_scripts_parse.py:112`. Spec: `../lanes/L6-core-central-waivers.md`.
- **L10** (expense judge with a squash/rebase merge queue): HELD. No merge queue is live in any repository, so it is moot today. EIE's ruleset has `required_linear_history`, so a MERGE-method queue there would hit it. Spec: `../lanes/L10-merge-group-scope.md`.
- **EIE's seven refused routing findings** stay blocking for EIE to fix itself: `tests/e2e/gate_loop/driver/gate_loop_driver.py:180` (two rules) and the peer-URL dict/kwarg values at `tests/e2e/gate_loop/rail.py:1701,1717,1729` and `tests/services/test_gate_registration.py:73,141`.
- **CEG `pytest.raises`/default-sentinel credential cases**: declined as rule changes. CEG worked around them.

## 5. Lanes not started, with the exact next action

- **FIRST NEXT ACTION: advance Core's SDK to l9-ci-sdk main `e9407b71054eca7d2c1c2fdef9e63e6dbf268a02`.**
  - Why: SDK main has moved past the admitted e460ae52 (#153 merged after #404). Consumers' nightly scan gets the #152 credential fix and the #153 routing fix only through this advance.
  - Method, as in SDK-ADVANCE-1 option A:
    1. Add `e9407b71` to `supported` in `.l9/sdk-compatibility.yaml`. Its requirements are byte-identical to 7de738e9 (checked); give it a dated comment naming sdk#150, #152 and #153. Do not move the default.
    2. Move the default and run `python tools/render_sdk_pins.py`. This goes WITH the PIN-2b conversion, because the pinned provision-sdk admits only what its own manifest lists.
  - Do NOT move the default alone: every consumer's nightly scan would fail with "sdk-revision is not listed".

- **PIN-2b** (do not start without a new master assignment). It is the conversion half of operator decision M14 (`$/`); PIN-2a (#403) is on `main` (`af950848`), so the conversion is no longer blocked by the org checkers. It is a new PR from `main` and carries:
  - every Core action reference inside Core's OWN workflows converted to `$/.github/actions/<name>`: org-ci.yml, central-semgrep.yml, nightly-sink.yml, analyze-semgrep.yml and the rest. The promotion-canary head and base legs keep explicit SHA pins, through the reduced advance tool;
  - `tools/advance_core_action_pins.py` and `tools/check_core_pin_ancestry.py` reduced to the workflows that still pin by SHA, with their tests;
  - fixes for the defects the auditor found on the first build:
    - matchers that still expect SHA pins: `tests/workflows/test_artifact_handoff_producers.py:40`, `tests/workflows/test_phase_4_workflows.py:107`, `tests/governance/test_constellation_scope.py:198-204`;
    - `tools/ci_runtime_invariants.py` L9_CI_CORE_003;
    - `publish-analysis.yml:35` and `publish-sarif.yml:32`: their `sdk-revision` input defaults go into the render set;
    - Sonar S5850 at `tools/promotion_canary.py:962` and S3776 at `validate_release.py:202`;
  - the SDK default moved to the newest admitted SDK (now `e9407b71`, after the first next action), with `python tools/render_sdk_pins.py`;
  - the master's conditions (a) to (e) from 2026-12-01 22:16Z:
    - (a) per workflow, a real run proving `$/` resolves to Core at the running commit, in each trigger context (schedule, workflow_call, workflow_dispatch). Anything not provable by a run stays SHA-pinned and is listed;
    - (b) the nightly evidence records the Core and SDK revisions it ran;
    - (c) a kill switch: one PR (manifest default plus render) freezes consumers on a known-good SDK, with a test;
    - (d) the canary judges the new pins and the new SDK together;
    - (e) sha-pins accepts `$/` only for the repository's own actions;
  - the AGENTS.md amendment as an append-only dated section, never an in-place edit of §8/§16. Builder A's draft wording is in its transcript (session_013kCcgL3yNz1knTXgAVd41d, 20:23:36Z). The operator must approve that wording: send it in the ready line.
  - The auditor's 2b tests and builder A's 2b build exist only as local commits (section 8). A new session must rebuild them from this list unless those sessions are revived.
- **PIN-4** (pin-only PR definition plus a callable checker). It needs PIN-1's render tool, which has merged. It must implement PIN-LAW below and accept both identity shapes: a SHA, or Gate_SDK's tag plus lock. Gate_SDK forbids SHA refs (`contracts/RELEASE_IDENTITY_LEDGER.json:12-13`).
- **PIN-LAW, CANONICAL_LAW §6.2.18** (APPROVED by the master 2026-12-01). It lives in Cursor-Governance and is unpublished there. The checker must:
  - diff exactly the single-source manifest lines plus byte-reproducible rendered files;
  - require that the new revision is reachable from the upstream default branch;
  - accept both identity shapes;
  - require a named canary check on the exact upstream commit, readable by the consumer's merge automation.
- **PIN-3** (consumer canary becomes a required check upstream). Not started; it follows PIN-1.
- **CI-CLASS build**: spec merged (#401/#402/#405). NO build until the operator has seen the summary. Design rule (option (c)): never skip a required org-ci job; a lean job runs a short step that exits 0 under the same name and falls back to the full body on any classifier error.
- **M18** (org ruleset strictness): pending with the operator. The master recommends KEEP-LOOSE. Drift for the .github owner: the ruleset file says strict is `true` at `:34`, but the live org ruleset returns `false`.

## 6. Status at publication

- #403 and l9-ci-sdk#153 passed independent audit and were merged by the master at 23:41Z.
- At 23:59Z the operator halted all lanes except Cursor-Governance. Core has no lane running.
- The EIE acceptance re-scan ran (section 2), and the EIE CTO was notified.
- Builder A's two test conflicts were resolved without a ruling or a test edit:
  - the actionlint ignore scope was fixed by auditor commit `0d8bc606`;
  - the canary-leg conflict was settled by the master's ruling that head and
    base legs keep SHA pins.

### 6a. Consumer acceptance re-scan recipe (GitHub only; reproduces the central verdict)

1. Shallow-fetch l9-ci-sdk at the SDK under test into `sdk/`, l9-ci-core at
   Core main into `core/`, and the consumer at its SHA into `consumer/`.
2. Install two venvs, because the pins conflict:
   - `python3 -m venv venv && venv/bin/pip install -r sdk/requirements.txt`
   - `python3 -m venv semgrep-venv && semgrep-venv/bin/pip install semgrep==1.186.0`
3. Stage the SDK: `mkdir -p consumer/.l9/runtime/sdk/source && cp -r sdk/l9_ci consumer/.l9/runtime/sdk/source/`.
4. Build the policy: `policy.json` = `core/.github/actions/resolve-governance/semgrep-policy.yaml` as JSON.
   If the consumer's `.l9/ci.json` is not `product_kind: node`, set the rules in
   `constellation-node-rules.json` `gate_routing_rules` to
   `{policy_key: routing.constellation-node-only, mode: disabled}`.
5. Scan, in `consumer/`:
   `PYTHONPATH=.l9/runtime/sdk/source PATH=$W/venv/bin:$W/semgrep-venv/bin:/usr/bin:/bin python -P -m l9_ci semgrep run --language python --root . --output bundle.json --raw-output raw.json --snapshot-id <sha> --revision <sha> --policy policy.json --identity-map ../core/.github/actions/resolve-governance/identity-maps/python.yaml --required --no-registry-config`
6. Gate: `python -P -m l9_ci gate evaluate --bundle bundle.json --output gate.json --no-strict-unresolved`.
   A finding is blocking when its `finding_id` is in `gate.json` `blocking_finding_ids`.
   No baseline and no waivers are applied, so the counts are absolute.

## 7. Decisions

D1b, D7, D9, M1, M2, M3, M5 and M13 are in `cto-mode/decisions.json` below and
in `../DECISIONS.md`, which also holds D2a-c to D8, M4 and M6. Decisions made
after the last `decisions.json` write:

| Id | Question | Answer | Who | When (UTC) |
|---|---|---|---|---|
| M14 | How Core's actions follow the workflow revision (PIN-2) | `$/` self-reference; the RUNNER_TEMP path is rejected | operator via master | 2026-12-01 20:30 |
| PIN-2 scope | Only org-ci's 5 actions, or all of Core's own workflows? | (1): all of Core's own workflows; canary head/base legs stay SHA-pinned; conditions (a)–(e) | master | 2026-12-01 22:16 |
| PIN-LAW | CANONICAL_LAW §6.2.18 pin-only PR law | APPROVED; text in Cursor-Governance, unpublished | master | 2026-12-01 20:30 |
| PIN order | Sequence of the pin lanes | L9b → PIN-1 → PIN-2 → PIN-4 | this CTO, accepted | 2026-12-01 20:31 |
| PIN-2 split | `$/` usage cannot pass org sha-pins until main accepts it | Two phases: 2a (checkers, #403) then 2b (conversion) | this CTO | 2026-12-01 22:39 |
| SDK-ADVANCE | Move the default to e460ae52 | Step 1 supported-only (#404, merged); step 2 rides in PIN-2b | this CTO, accepted | 2026-12-01 22:00 |
| SDK-CRED route | New `ruleid:` positives are permanent central findings | Route A: positives in a `.pyfixture` | this CTO, accepted | 2026-12-01 21:06 |
| L8b receipt | Stale STOP LOOPING receipt from an environmental failure | Cleared once, with the evidence copied first | this CTO, accepted | 2026-12-01 21:06 |
| #151 history | gitleaks flags fixture values in intermediate commits | Republish on a clean history (#152); no force-push, no allowlist | this CTO | 2026-12-01 21:35 |
| CI-CLASS skip | Is job-level `if:` skipping safe under the `workflows` rule? | Option (c): never skip; unverified, so forbidden | master | 2026-12-01 22:18 |
| EIE routing FPs | 20 findings | 13 candidates (12 TestClient calls, if the receiver is provable; 1 assert comparand), 7 refused | this CTO | 2026-12-01 21:28 |
| CEG credential FPs | `pytest.raises`/default sentinel | Declined (would hide real secrets) | this CTO | 2026-12-01 21:22 |
| GitGuardian 42529593 | False positive on the `vars.L9_API_KEY_ID_1` fixture (#152) | The operator marks it; no agent touches it | master | 2026-12-01 21:56 |
| Cycle time | Audit timing | The audit starts when a PR opens; no re-audit for a pure merge of main; ready line without batching | master directive | 2026-12-01 21:22 |
| Wind-down | Swarm | No new assignments; finish what is in flight; handoff kept in git | operator via master | 2026-12-01 23:37 |

## 8. Pool record

| Agent | Session | Last lane | Final state | Archived |
|---|---|---|---|---|
| builder A | session_013kCcgL3yNz1knTXgAVd41d | PIN-2a (#403) | stood down; no local-only work. The first 2b build is commit `ee337f84e234d9561d6e59062e8d024008a2f3ce`. The branch was deleted after #403 merged; the commit is still fetchable by SHA and through `refs/pull/403/head` history. Treat it as reference only, since it predates the defect list in section 5 | after CONTINGENT DONE |
| builder B | session_013kCcgPDWh1bYNL6Nw6qTkR | SDK-ADVANCE step 1 (#404), CI-CLASS rev 3 (#405) | done; local commit `96563daa` (superseded render attempt, unpushed by design) | yes, 23:05Z |
| builder C | session_013kCcgKZEVHrFQB29xBzmre | PIN-INV, MQ-FACTS, CI-CLASS spec (#401/#402), ROUTING-2 build (l9-ci-sdk#153) | done, no unpushed work | yes, 23:05Z |
| auditor | session_013kCcgLURJKLqwVqvA9hxom | AUDIT-153 PASS, AUDIT-403 PASS, #406 closed | stood down. **The PIN-2b tests were LOST at archive (23:43Z) and are not recoverable.** Unarchived at 23:48Z, the session came up in a fresh container: `33d1b0b4` (`5100483c`, `3cbd3087`, `a7612568`), the backup `16c805da` (`01404fe4`, `ceaa132f`) and the worktree are all gone. None was ever on GitHub. Historical only, also gone: l9-ci-sdk `57e13bf` (superseded by sdk#149/#150) and `audit/390-5ff6082` (= merged #390) | yes, 23:43Z, briefly unarchived 23:48Z to check |

The PIN-2b auditor tests are lost (see the auditor row). A new PIN-2b lane
rewrites them, tests first, from section 5. The items: (a) org-ci uses `$/` for
Core's actions; (c) the actionlint ignore covers exactly the `$/` workflows;
(d) the advance tool and ancestry check drop converted workflows; (f) NOT_RUN
lane-doc items; (1) no Core SHA pin outside an explicit canary allowlist;
(2) a one-PR kill switch that includes `sdk-revision` input defaults; (3) the
nightly scan records the Core revision; (5) one NOT_RUN trigger-context line per
converted workflow. Builder A's first 2b build is commit `ee337f84`, kept for
reference. Archiving the auditor before its local commits were published was my
error, against the wind-down rule "no unpushed commits"; it is recorded here as
lesson 2. Nothing else is unpushed.

## 9. Open findings and hazards

- **SAFETY:** do not run `environment/agents/tools/test_validators.py` in any Cursor-Governance tree unless `git merge-base --is-ancestor 34ba5ce3 HEAD` succeeds there. Older trees still delete `$TMPDIR`.
- **F9:** closed by L8b. **F10** (rule-test fixtures inside the org scan): the held design remains, and the route-A `.pyfixture` precedent is the working answer.
- **Pin lag:** a fix to SDK rule fixtures is judged by Core's pinned SDK rules (the L8 deadlock). Use the L8a/L8b two-phase method or `.pyfixture`.
- **The same deadlock hits checkers:** org sha-pins and actionlint run from Core `main`, so a new reference form needs the checker change merged first. That is the PIN-2 split.
- **Inventory gaps (PIN-INV)** belonging to other CTOs, reported to the master:
  - Cursor-Governance `governance.yml:5-9` has a three-way pin check over two files that do not exist;
  - Cursor-Governance `ops/ci_parity/tools.yaml:100,113` still names SDK 4a887396;
  - product repositories' `l9-release.yml` Core pin `89c9bc4e` is untested;
  - the `.github` ↔ Cursor-Governance composer pin cycle;
  - G28 is blocked on .github #286.

## 10. Scheduled runs after this session

- **Core nightly dispatch, 07:17Z on 2026-12-02** (org-nightly-dispatch.yml). It is the first run under SDK 7de738e9, and the first with Gate admitted (L7).
  - Expected: Gate ELIGIBLE and dispatched; other consumers unchanged against run 46599221411; absolute blocking counts down 218 → 159 overall, with no rule rising.
  - A failure means the L7 or L9b runtime proof fails. Read the apply run's conclusion first; an UNKNOWN_PERMISSION 404 means the Gate workflow permission is missing.
  - Rollback: one advance_core_action_pins.py PR back to 626a744, then revert #395 if needed.
- **Nightly sink, about 08:47Z on 2026-12-02.** It is the first runtime proof for L4 (issue body ≤ 65,536 characters; 422 logged) and L5a (tracked files only; per-category drop counts). A 422 or a missing count means L4/L5a regressed.
- Both proofs were NOT_RUN at hand-off.

## 11. Rework lessons

### Lesson 1: the #403 split

- **Cause:** I re-ruled the PIN-2 split (#403 = 2b) while builder A was already restructuring #403 into 2a. The auditor then built a duplicate 2a PR (#406). That cost about 40 minutes and a second audit cycle.
- **Lesson:** give one ruling per question. Before re-ruling, read the current head and the builder's last report, and name the PR each phase lives on in the first ruling.
- **Technical lesson:** a change to what org-wide checks accept must merge before any change that relies on it. Required checks run from Core `main`, not from the PR.

### Lesson 2: archiving with local commits

- **What happened:** I archived the auditor while its PIN-2b tests existed only
  in its container, and recorded them as "local only". The archive destroyed
  them.
- **Rule:** before archiving any agent, publish its keepable work once through
  `make pr` as a clean-stop PR, or record it as deliberately discarded.

## 12. `.l9/cto-mode/campaign.json` (verbatim, final at the 2026-12-01 halt)

```json
{
  "campaign": "ci-core-analyze-01",
  "checkin": {
    "cadence_min": 10,
    "last_digest": "sha256:44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",
    "last_tick_at": "2026-12-01T20:40:18Z"
  },
  "cto_session": "session_013kCcgMJhgAbGdAQ3qtoDwH",
  "grants_permission": false,
  "pool": [
    {
      "agent": "auditor",
      "lane": "AUDIT-153 AUDIT-403 (PIN-2b tests lost at archive)",
      "prs": [],
      "session": "session_013kCcgLURJKLqwVqvA9hxom",
      "state": "stood-down"
    },
    {
      "agent": "builder-A",
      "lane": "PIN-2a #403 merged",
      "prs": [],
      "session": "session_013kCcgL3yNz1knTXgAVd41d",
      "state": "stood-down"
    },
    {
      "agent": "builder-B",
      "lane": "SDK-ADVANCE-1 #404, CI-CLASS rev3 #405",
      "prs": [],
      "session": "session_013kCcgPDWh1bYNL6Nw6qTkR",
      "state": "stood-down"
    },
    {
      "agent": "builder-C",
      "lane": "PIN-INV, CI-CLASS #401/#402, ROUTING-2 sdk#153",
      "prs": [],
      "session": "session_013kCcgKZEVHrFQB29xBzmre",
      "state": "stood-down"
    }
  ],
  "repos": [
    "Quantum-L9/l9-ci-core"
  ],
  "schema": "l9.cto-campaign/v1",
  "train": null,
  "updated_at": "2026-12-01T23:56:12Z"
}
```

## 13. `.l9/cto-mode/decisions.json` (verbatim, final at the halt; the registry mirror was refused, see ../EVIDENCE.md)

```json
{
  "decisions": [
    {
      "answer": "A",
      "answered_at": "2026-12-01T16:29:19Z",
      "asked_at": "2026-12-01T16:29:17Z",
      "id": "D7",
      "note": "master 2026-12-01T12:5xZ; recorded from docs/campaigns/ci-core-analyze-01/DECISIONS.md at 7855b3a",
      "options": [
        {
          "key": "A",
          "text": "(a) RELEASED \u2014 judge and upload only results located in tracked files of the scanned revision; per-category dropped counts in the issue; ./.l9/runtime in bandit's exclude; after L4, same builder. (b) HELD \u2014 operator chooses baseline-per-category, fix-to-zero-first, or per-class waivers once (a) gives real counts"
        }
      ],
      "question": "Nightly sink scope and ratchet (F7, F8): lane L5",
      "recommended": "A",
      "state": "answered",
      "supersedes": null
    },
    {
      "answer": "A",
      "answered_at": "2026-12-01T16:29:22Z",
      "asked_at": "2026-12-01T16:29:20Z",
      "id": "D1b",
      "note": "master brief NON-GOALS; DECISIONS.md at 7855b3a",
      "options": [
        {
          "key": "A",
          "text": "Unknown stays fail-closed; no allowlist; no per-repo exemption; no .github/facade/consumer edits; no tag cut without GATE"
        }
      ],
      "question": "Scope boundaries",
      "recommended": "A",
      "state": "answered",
      "supersedes": null
    },
    {
      "answer": "H",
      "answered_at": "2026-12-01T16:31:44Z",
      "asked_at": "2026-12-01T16:31:43Z",
      "id": "D9",
      "note": "master CTO ANSWER 2026-12-01T16:31Z",
      "options": [
        {
          "key": "H",
          "text": "L6 HELD (operator call); SDK narrowing put to operator as M3 (recommend narrow SDK rules first, waive only remainder); both specs written as held designs in the pack; dispatch neither"
        }
      ],
      "question": "CEG 91 central Semgrep FPs: Core lane L6 (scoped expiring central waivers) and SDK rule narrowing",
      "recommended": "H",
      "state": "answered",
      "supersedes": null
    },
    {
      "answer": "S",
      "answered_at": "2026-12-01T16:31:47Z",
      "asked_at": "2026-12-01T16:31:45Z",
      "id": "M1",
      "note": "operator M1 via master 2026-12-01T16:31Z",
      "options": [
        {
          "key": "S",
          "text": "STANDING \u2014 master merges on each ready line with required checks green and auditor PASS bound to the exact head; docs-only exempt"
        }
      ],
      "question": "Merge rule",
      "recommended": "S",
      "state": "answered",
      "supersedes": null
    },
    {
      "answer": "A",
      "answered_at": "2026-12-01T16:42:04Z",
      "asked_at": "2026-12-01T16:42:02Z",
      "id": "M2",
      "note": "operator 'Use recommended' via master 2026-12-01T16:37Z",
      "options": [
        {
          "key": "A",
          "text": "Core admits Gate (lane L7); Gate CTO retires l9-nightly.yml in one Gate PR in the same change set; merge order is the CTO's to propose"
        }
      ],
      "question": "Admit Constellation.Gate as a deep nightly entry point?",
      "recommended": "A",
      "state": "answered",
      "supersedes": null
    },
    {
      "answer": "SDK",
      "answered_at": "2026-12-01T16:42:06Z",
      "asked_at": "2026-12-01T16:42:05Z",
      "id": "M3",
      "note": "operator 'Use recommended' via master 2026-12-01T16:37Z",
      "options": [
        {
          "key": "SDK",
          "text": "l9-ci-sdk joins the set for lane L8 only (narrow the four rules by shape, tests first, native ids kept); one extra coding agent allowed; L6 HELD until L8 merges and real counts exist; no SDK tag or release without master GATE"
        }
      ],
      "question": "Who fixes the 59 routing/transport false positives?",
      "recommended": "SDK",
      "state": "answered",
      "supersedes": null
    },
    {
      "answer": "1",
      "answered_at": "2026-12-01T17:53:24Z",
      "asked_at": "2026-12-01T17:53:22Z",
      "id": "M5",
      "note": "master CTO ANSWER 2026-12-01T17:52Z",
      "options": [
        {
          "key": "1",
          "text": "Two-phase rules/95 exception: L8a without the three raw-dict ok: cases (auditor removes them), Core SDK pin advance as build-for-evidence lane (canary per consumer, semgrep verdict before/after, rollback, no ready line), L8b restores the cases opened alongside the pin advance; open finding until L8b merges; no L9_CI_PARITY bypass, no waiver, no reshaped fixtures"
        }
      ],
      "question": "L8 publication under the Core SDK pin lag",
      "recommended": "1",
      "state": "answered",
      "supersedes": null
    },
    {
      "answer": "F",
      "answered_at": "2026-12-01T20:10:59Z",
      "asked_at": "2026-12-01T20:10:57Z",
      "id": "M13",
      "note": "operator M13 via master 2026-12-01T20:10Z",
      "options": [
        {
          "key": "F",
          "text": "FLOAT WITH THE GATE UPSTREAM, order (1) finish L9b (ready line when audit PASS, canary green on current heads with no blocking rise, 8 audit-exceptions re-read, rollback stated; else CTO-QUESTION), then L8b; (2) simplify: PIN-1 single source (.l9/sdk-compatibility.yaml only hand-written place, render tool + --check, regeneration in deterministic publish prep, no CI commits), PIN-2 one-phase (verify-first spike: consume Core actions from the workflow_sha checkout; fallback one tool opens both PRs, one decision); (3) automate: PIN-3 gate upstream (consumer canary required on SDK PRs; Core follows SDK by run-time resolve or bot PR; both shapes with cost/failure modes), PIN-4 mechanical pin-only PR definition + callable checker; PIN-INV first; no change to merge authority or gate strictness"
        }
      ],
      "question": "Internal pins: future model",
      "recommended": "F",
      "state": "answered",
      "supersedes": null
    },
    {
      "answer": null,
      "answered_at": null,
      "asked_at": "2026-12-01T23:56:25Z",
      "id": "M14",
      "options": [
        {
          "key": "S",
          "text": "$/ self-reference for Core actions; RUNNER_TEMP path rejected"
        }
      ],
      "question": "How Core's actions follow the workflow revision (PIN-2)",
      "recommended": "S",
      "state": "pending",
      "supersedes": null
    },
    {
      "answer": null,
      "answered_at": null,
      "asked_at": "2026-12-01T23:56:26Z",
      "id": "PIN-LAW",
      "options": [
        {
          "key": "A",
          "text": "APPROVED; checker diffs only manifest lines + byte-reproducible renders, revision reachable from upstream default, SHA or tag+lock identity, named canary on exact upstream commit; text in Cursor-Governance, unpublished"
        }
      ],
      "question": "CANONICAL_LAW 6.2.18 pin-only PR law",
      "recommended": "A",
      "state": "pending",
      "supersedes": null
    },
    {
      "answer": null,
      "answered_at": null,
      "asked_at": "2026-12-01T23:56:27Z",
      "id": "PIN-ORDER",
      "options": [
        {
          "key": "A",
          "text": "L9b, PIN-1, PIN-2, PIN-4"
        }
      ],
      "question": "Sequence of pin lanes",
      "recommended": "A",
      "state": "pending",
      "supersedes": null
    },
    {
      "answer": null,
      "answered_at": null,
      "asked_at": "2026-12-01T23:56:28Z",
      "id": "PIN2-SCOPE",
      "options": [
        {
          "key": "1",
          "text": "All Core-own workflows to $/; promotion-canary head/base legs keep SHA pins; conditions a-e (real-run proof per trigger, nightly evidence records Core+SDK rev, kill switch test, SDK default rides with canary, sha-pins $/ only for own actions)"
        }
      ],
      "question": "PIN-2 scope",
      "recommended": "1",
      "state": "pending",
      "supersedes": null
    },
    {
      "answer": null,
      "answered_at": null,
      "asked_at": "2026-12-01T23:56:29Z",
      "id": "PIN2-SPLIT",
      "options": [
        {
          "key": "A",
          "text": "Two phases: 2a checkers (#403, merged af950848) then 2b conversion (not started)"
        }
      ],
      "question": "$/ usage cannot pass org sha-pins until main accepts it",
      "recommended": "A",
      "state": "pending",
      "supersedes": null
    },
    {
      "answer": null,
      "answered_at": null,
      "asked_at": "2026-12-01T23:56:30Z",
      "id": "SDK-ADVANCE",
      "options": [
        {
          "key": "A",
          "text": "Step 1 supported-only (#404 merged); step 2 default+render rides in PIN-2b"
        }
      ],
      "question": "Move SDK default to e460ae52",
      "recommended": "A",
      "state": "pending",
      "supersedes": null
    },
    {
      "answer": null,
      "answered_at": null,
      "asked_at": "2026-12-01T23:56:31Z",
      "id": "SDK-CRED-ROUTE",
      "options": [
        {
          "key": "A",
          "text": "Route A: positives in a .pyfixture"
        }
      ],
      "question": "New ruleid positives are permanent central findings",
      "recommended": "A",
      "state": "pending",
      "supersedes": null
    },
    {
      "answer": null,
      "answered_at": null,
      "asked_at": "2026-12-01T23:56:32Z",
      "id": "CI-CLASS-SKIP",
      "options": [
        {
          "key": "C",
          "text": "Option (c): never skip a required org-ci job; lean job runs a short step exiting 0; unverified skip forbidden"
        }
      ],
      "question": "Is job-level if: skipping safe under the workflows rule?",
      "recommended": "C",
      "state": "pending",
      "supersedes": null
    },
    {
      "answer": null,
      "answered_at": null,
      "asked_at": "2026-12-01T23:56:33Z",
      "id": "WIND-DOWN",
      "options": [
        {
          "key": "A",
          "text": "No new assignments; finish in-flight work; handoff in git; halt all lanes except Cursor-Governance (23:59Z)"
        }
      ],
      "question": "Swarm",
      "recommended": "A",
      "state": "pending",
      "supersedes": null
    }
  ],
  "grants_permission": false,
  "schema": "l9.cto-decisions/v1"
}
```

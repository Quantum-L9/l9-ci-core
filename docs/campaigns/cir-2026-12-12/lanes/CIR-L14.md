# CIR-L14: why Night Three's findings sink went red, classified by owner

Campaign `cir-2026-12-12` (CTO-CI-RELIABILITY). Brief sha256
`f64e4f239908155bef4efec40505d5875bdf9a5300795887fe93ae24bb8305d1` (CTO ASSIGN
CIR-A32). This lane changes documentation only. It touches no workflow, no
tool, no config, nothing under `.l9/`, no waiver, no baseline and no snapshot.

Base: `origin/main` @ `afbaa1aa`. Governing projection:
`l9.projection/coding-agent-execution@1`, bundle `@acbd296b0714`. The
classification applies L9-UNKNOWN-001 (what is not proven stays Unknown) and
L9-EVIDENCE-001 (a receipt attests to its own observation only).

## Verdict

Every one of the 20 red legs is explained by two causes:

1. **19 legs: the Semgrep `python` category rose.** The cause is **(a) genuine
   wider coverage**: l9-ci-sdk `dd10fb2` (#178, l9-ci-sdk#158) widened
   `L9-PYTHON-BROAD-EXCEPT` in place. The SDK became Core's default at
   `0ce94d7` (l9-ci 2.1.1, Core #560) and reached the sink through the pin
   advance in Core #569. It is not a scope regression, double counting or a
   wrong config (evidence below).
2. **1 leg: `l9-constellation-ingest`.** The dependency audit was incomplete:
   `pip-audit` found no lock file (`not_executed (no lock file)`, lock
   `requirements.txt`). This was the repository's first nightly. Core #566
   (`d9365490`) admitted it to the nightly population on 2026-12-12. This is
   a consumer gap, not a Core regression.

The other attributions in the brief do not hold:

| Brief attribution | Measured | Classification |
|---|---|---|
| gitleaks "secret in the tree" on 5 legs (EIE, `.github`, l9-state, l9-meta-injector, l9-semantic-compiler-engine) | gitleaks did not rise on any of them: 5→5, 1→1, 2→2, 10→10, 7→7 open. The same count was found on Night Two, at the same scope (`GITLEAKS_TARGET: dir`, `GITLEAKS_SCOPE: history`, defaults + 11 Core rules). The gitleaks step concluded `success` on both nights. | Standing findings reported every night. They are not new content and not newly detected, and none of them failed the ratchet. Each of the 5 legs failed on its `python` category only (table below). |
| Biome format on CEG and l9-ci-debt-intelligence | `biome` is an advisory category (`ADVISORY_CATEGORIES`, `tools/nightly_sink.py`): listed, never counted. | Not a cause. Both legs failed on `python` (28→115, 0→2). |
| pip-audit, no lock, on l9-constellation-ingest | Confirmed (cause 2). | Consumer: the repository declares `requirements.txt`, with no lock that `pip-audit` audits. |

## Evidence: the Semgrep rise

Sources:
- The sink run's own artifacts (`l9-semgrep-nightly-*`): 29 SARIF files on
  Night Three (run 49089340838 @ `afbaa1a`) and 19 on Night Two (run
  48954469846 @ `7662a65`).
- Each red leg's verdict line (`"categories"`) from its job log.

Code-scanning alert APIs are not readable from this session (HTTP 403), so
every count is the sink's own SARIF or its own verdict.

### What changed (SDK `342f80b..0ce94d7`, 15 commits)

| Commit | Change | Effect on Night Three |
|---|---|---|
| `dd10fb2` (#178) | `l9.baseline.python.broad-except` now also flags `except Exception as e`, `except BaseException`, tuple handlers, `builtins.Exception`, a broad handler after a narrow one, and any try with `else`/`finally`. Same id, severity and `mode: shadow`; still anchored on the `try`. | **The cause.** Its lane spec (R-SDK-158) predicted "SDK 1→20, Cursor-Governance 0→260", and named this ratchet: "Each owner needs to re-baseline that ratchet, not suppress it". Measured: SDK 1→20, Cursor-Governance 1→274. |
| `65c53e6` (#165) | `provider_rule_id` no longer embeds the absolute checkout path. | Changes the provider id only. The SARIF `ruleId` the sink counts is `L9-PYTHON-BROAD-EXCEPT` on both nights. Not a cause. |
| `0f215f0` (#170) | Coverage is PARTIAL only on total identity loss. | Affects coverage status, not finding counts. Not a cause. |
| `2e996d4` (#169), `1710885` (#185) | Routing-rule precision (fewer findings). | Not a cause. |

Core `ca586f3..7662a65` changed no Semgrep planning, ruleset, config, or
include/exclude scope on the sink path. The gitleaks step in `org-ci.yml` is
byte-identical between the two sink revisions.

### Per-repository counts (sink SARIF, all rules; `L9-PYTHON-BROAD-EXCEPT` in brackets)

| Repository | Night Two | Night Three | Ratchet `python` category (verdict) |
|---|---|---|---|
| Cursor-Governance | 2 [1] | 275 [274] | 1→275 |
| Cognitive.Engine.Graphs | 28 [25] | 115 [112] | 28→115 |
| Enrichment.Inference.Engine | 0 [0] | 108 [108] | 0→108 |
| l9-semantic-compiler-engine | 5 [5] | 27 [27] | 5→27 |
| l9-ci-debt-lsp | 0 [0] | 21 [21] | 0→21 |
| l9-ci-sdk | 1 [1] | 20 [20] | 1→20 |
| l9-deploy | 2 [2] | 16 [16] | 2→16 |
| `.github` | 1 [1] | 10 [10] | 1→10 |
| l9-ci-core | 4 [2] | 10 [8] | 4→10 |
| l9-harness | 0 [0] | 9 [9] | 0→9 |
| l9-meta-injector | 0 [0] | 0 [0] | 1→7: **Unknown source** (see below) |
| l9-node-template | 0 [0] | 5 [5] | 0→5 |
| l9-repo-template | 2 [2] | 4 [4] | 2→4 |
| l9-constellation-topology | 1 [1] | 3 [3] | 1→3 |
| l9-ci-debt-resolver | 0 [0] | 3 [3] | 0→3 |
| l9-conformance | 0 [0] | 2 [2] | 0→2 |
| l9-ci-debt-intelligence | 0 [0] | 2 [2] | 0→2 |
| l9-state | 0 [0] | 2 [2] | 0→2 |
| l9-assurance | 0 [0] | 1 [1] | 0→1 |

Repositories new to the nightly population on Night Three (Core #566 and
earlier admissions) set baselines and were not judged: constellation-gate 16
[16], gate-sdk 20 [17], l9-graphiti-memory 64 [61], l9-cognitive-runtime 5
[5], l9-observability-core 1 [1], l9-pr-repair 3 [3], website-bot 2 [0],
seo-bot 0, quantum-website-cursor 0.

**l9-meta-injector:** its Night Three Semgrep report scanned 173 paths with 0
results and 0 errors. Its ratchet nonetheless counted 7 open `python`
alerts (769–775). Those alerts were therefore uploaded into the same
code-scanning category by another analysis, not by this sink leg. Which
analysis, and which rule, is **Unknown** from here: the alerts API is
refused (HTTP 403).

### Why (a) and not (b)

- **Rule, not scope.** In the three largest repositories, all 468 new results
  (Cursor-Governance 273, CEG 87, EIE 108) are `L9-PYTHON-BROAD-EXCEPT`. Every
  other rule's count is unchanged night over night (Cursor-Governance 1→1,
  CEG 3→3, EIE 0→0).
- **No vendored, generated, fixture or test paths.** Across Cursor-Governance
  (274), CEG (112) and EIE (108), 0 hits fall under `vendor`,
  `third_party`, `generated`, `node_modules`, `fixture(s)` or `test(s)`
  path segments. The hits are in `ops/`, `environment/`, `skills/`, `tools/`,
  `engine/`, `chassis/` and `app/`.
- **No duplicate SARIF or double counting.** Each repository uploaded one
  SARIF run. Every `L9-PYTHON-BROAD-EXCEPT` result has a distinct
  `uri:startLine` (274/274, 112/112, 108/108 unique).
- **Each sampled hit is a real broad handler.** Thirteen alerts were checked
  against source. The finding is anchored on the `try`; the broad handler
  named is the one inside that `try`. Paths only; no values.

| Repository | Path:line (the `try`) | Broad handler in that `try` |
|---|---|---|
| Cursor-Governance | `environment/program-execution/integrations/autonomy-control-plane/worker_effect_hook.py:175` | third handler `except Exception as exc` (after `HookDenied`) |
| Cursor-Governance | `ops/scripts/session_end_dirt_close.py:614` | `except Exception as exc` (after `SystemExit`) |
| Cursor-Governance | `ops/scripts/reconcile_claude_commands.py:303` | `except Exception as exc` |
| Cursor-Governance | `environment/program-execution/core/program-execution-controller-template/scripts/pec/blueprint.py:550` | `except Exception as exc` |
| Cursor-Governance | `skills/l9-structured-reasoning/scripts/validate_skill.py:130` | `except Exception as exc` |
| Cognitive.Engine.Graphs | `tools/check_compliance_layout.py:56` | `except Exception as exc` with `else:` |
| Cognitive.Engine.Graphs | `engine/gds/scheduler.py:1459` | `except Exception as e` |
| Cognitive.Engine.Graphs | `engine/boot.py:426` | `except Exception as exc` (after `asyncio.CancelledError`) |
| Cognitive.Engine.Graphs | `engine/graph/driver.py:412` | `except Exception as exc` |
| Enrichment.Inference.Engine | `app/services/crm/observed_association_core.py:686` | `except Exception as exc` |
| Enrichment.Inference.Engine | `scripts/validate_phase5_readiness.py:132` | `except Exception as exc` |
| Enrichment.Inference.Engine | `app/api/v1/converge.py:968` | `except Exception as exc` |
| Enrichment.Inference.Engine | `app/services/event_contract_guard.py:95` | `except Exception as exc` |

Every sampled hit is the bound form `except Exception as …`. The rule matched
none of these before `dd10fb2`, and `dd10fb2` names this form as its fix.

## What this lane does not do

- **No suppression, waiver, baseline reset or weakened rule (CIR-005).** The
  per-repository table above is the remediation input. The broad handlers are
  the consumers' to narrow, each in its own repository.
- **No rollback of the SDK default or of the Core pins.** Rollback is
  justified only by a proven (b), and (b) is not proven.
- **No dispatch or rerun (CIR-001).** The next natural sink is the proof.
- **No code change.** The question below is the only Core change in view.
  It touches a gate, so it is the CTO's to rule on.

## Open question (CTO-QUESTION, not acted on)

Core's own Semgrep policy says this rule is advisory, and the sink's ratchet
counts it as blocking.

- Policy: `.github/actions/resolve-governance/semgrep-policy.yaml`, version 4,
  keys both broad-except ids as `mode: advisory`, policy key
  `hygiene.python.broad-except`. Core #560 (`afdf1682`) moved
  `analyze-semgrep` to that policy for exactly this rule.
- Ratchet: `tools/nightly_sink.py` treats only the `biome` and `bandit`
  categories as advisory (`ADVISORY_CATEGORIES`). Every other open alert in
  the `python` category counts toward the ratchet, whatever its policy mode.

Should the ratchet list policy-advisory Semgrep alerts apart, as it already
does for Biome and bandit? That would change what the gate counts, so this
lane does not decide it. Either way, the 19 per-repository counts above stand
as the record.

## Residual risk

- l9-meta-injector's 7 counted `python` alerts have an Unknown source.
- Code-scanning alert identities were not read (HTTP 403). The counts are the
  sink's SARIF and verdicts.
- `dd10fb2`'s widening will appear in every future consumer that adopts SDK
  2.1.1. Repositories not yet in the nightly population will step up on their
  first judged night after their baseline.

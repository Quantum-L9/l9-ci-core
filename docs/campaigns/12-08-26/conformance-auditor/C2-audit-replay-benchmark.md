# Lane C2 — historical audit replay benchmark harness

Campaign: conformance-auditor-2026-12-08. Repository: Quantum-L9/l9-ci-core.
Brief kind: builder. Runs outside required CI (operator decision D3(c)): no
workflow file, no change to `org-ci.yml`, no required check, no
`.l9/pr-classes.json` change.

Source (advisory, not law): Cursor-Governance `3ac557e`
`docs/campaigns/12-07-26/conformance-auditor/PR Audit skill.md` §5, §6 and
"Next Highest Leverage Move": replay historical PR Audit findings against
existing CI alone, CI + DeepSeek and CI + Mistral; measure unique reproducible
findings, false positives, inference cost, execution time and avoided
downstream repair. Precedent: `tools/pr_class_replay.py` (inputs are files,
no network by default, Markdown output).

## What was built

| Path | Role |
|---|---|
| `tools/audit_replay/corpus.py` | Loads and validates the versioned corpus manifest (`l9.audit-replay-corpus.v1`); refuses short shas, missing selection rule, witnesses without tests, duplicate ids. |
| `tools/audit_replay/providers.py` | Provider-neutral adapter: `FixtureProvider` (dry run) and `LiveChatProvider` (opt-in `--live`, OpenAI-format chat completions). |
| `tools/audit_replay/scoring.py` | Evidence-only matching of model findings to confirmed findings. |
| `tools/audit_replay/replay.py` | CLI; computes the three arms; Markdown or JSON (`l9.audit-replay-result.v1`). |
| `tools/audit_replay/providers.v1.json` | Non-secret provider configuration: endpoint, model, credential variable name, list price. |
| `tools/audit_replay/fixtures/dry_run.v1.json` | Synthetic fixture responses for the dry run and golden test. Not provider output. |
| `docs/.../C2-corpus/manifest.v1.json` | The seeded corpus. |
| `tests/tools/test_audit_replay.py` | Golden, no-socket, scoring-negative, corpus-validation and live-gating tests. |

Run: `python3 tools/audit_replay/replay.py --corpus docs/campaigns/12-08-26/conformance-auditor/C2-corpus/manifest.v1.json` (dry run is the default; `--format json` for machine output).

## Inference mechanism (searched first)

No provider-neutral inference or budget mechanism that Core can import exists
in the campaign repositories. The one found is Cursor-Governance
`environment/program-execution/peer_execution/inference_route.py`
(schema `l9.pe-inference-route.v1`): it routes a Program Execution worker's
backend and binds `DEEPSEEK_API_KEY` through `ops/secrets/capability_bind.py`.
It lives in Program Execution, an eviction target (CANONICAL_LAW
`PUBLISH_ASSURANCE_DECOUPLING_V1` item 5), and is not importable from Core. The
lane therefore adds the minimal adapter the brief allows, behind the explicit
`--live` flag. Its credential is read from the environment variable named in
`providers.v1.json` and is never written to a file, argument or output; an
unbound credential makes the run BLOCKED (exit 2), never a silent fixture run.

## Scoring

- A model finding is a true positive only if its subject is one of the
  confirmed finding's `subject_paths`, its claim contains one of the finding's
  `match_terms`, **and** the confirmed finding carries an executable witness.
- A match to a confirmed finding without a witness is reported as
  `unwitnessed` and never counts as a true positive.
- Every other model finding is a false positive. A model's statement that the
  change is correct carries no weight.
- A second match to the same confirmed finding is a duplicate, not a second
  finding.
- **unique** = matched by the model arm and not detected by CI at the audited
  head (`ci_detected`, recorded with its check-run evidence).
- **cost** = model tokens × list price per million; **wall** = CI wall time of
  the required check that ran at the audited head (when known) plus model
  latency, a sequential upper bound; **avoided repair** = unique findings whose
  corpus entry records a downstream repair.
- CI false positives are not in the corpus, so the CI row shows `n/a`.

## Corpus

`manifest.v1.json`, version `2026-12-08.1`. Selection rule (recorded in the
manifest): an AUDIT FAIL verdict by the independent campaign auditor on a pull
request in the campaign repository set, naming the exact head, each finding
with its failing subject and witness, followed by an AUDIT PASS on a head
containing the producer's repair. Witness files are pinned by sha256
recomputed from the repository at the recorded commit. No l9-pr-audit
`audit.json` bundle exists in the campaign repositories (searched 2026-12-08).

| Case | PR | Audited head | Finding | Witness | CI at head |
|---|---|---|---|---|---|
| `cg-1612-a5` | Cursor-Governance #1612 | `207e442` | F1: new test file in no required check | two existing guards, sha256 pinned | detected (required check failure, 819 s; name per `.l9/org-runtime-contract.yaml` `entrypoint.required_check.name`) |
| `cg-1613-a2` | Cursor-Governance #1613 | `62d9709` | F1: §6.2.22 heading omits §6.2.10 item 3 | auditor test at `f737ebb`, sha256 `6d77be72…` | not detected (no check encodes it; run cancelled) |

Further candidates exist (other AUDIT FAIL verdicts in the campaign
repositories); each enters only after its coordinates and witness are verified
under the rule. Two cases are a harness seed, not a sample large enough to
rank providers.

## Live run requirements (NOT RUN)

| Provider | Host | Credential (environment variable) | Model | List price / 1M tokens (in/out) |
|---|---|---|---|---|
| DeepSeek | `api.deepseek.com` (`/chat/completions`) | `DEEPSEEK_API_KEY` | `deepseek-v4-pro` | $1.32 / $3.96 peak; off-peak half |
| Mistral | `api.mistral.ai` (`/v1/chat/completions`) | `MISTRAL_API_KEY` | `mistral-large-latest` (id not verified) | $0.5 / $1.5 (pricing-page FAQ example; not verified per model) |

Also needed: a checkout of each case repository holding its base and head
(`--checkout Quantum-L9/Cursor-Governance=<path>`). As in
`tools/pr_class_replay.py`, every CLI path, the checkout included, must
resolve under Core's checkout, the working directory or a temp directory, and
the `git diff` call takes only full 40-hex revisions after `--end-of-options`. Budget: at the seeded size
and the fixture token counts, under $0.10 per provider per run; a run is
bounded by `max_diff_chars` per case. DeepSeek's Authorization header format
is not stated on the page read; `Bearer` (OpenAI format, as Mistral documents)
is assumed and unverified. Live results: NOT RUN.

## Acceptance

- `--dry-run` over the corpus yields the per-arm table byte-identically
  (golden test) with `socket.socket`, `socket.create_connection` and
  `urllib.request.urlopen` patched to fail.
- Negative tests: a correctness claim, right words on the wrong subject, an
  unconfirmed finding, and a match to an unwitnessed finding never count as a
  true positive.
- The corpus is versioned; every case carries full-sha coordinates; the
  selection rule is recorded.
- Live-run requirements above; live results NOT RUN.

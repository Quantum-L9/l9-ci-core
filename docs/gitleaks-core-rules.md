# Core gitleaks rules for every repository (2026-11-21)

A decision record, kept outside `docs/adr/` like
[`security-checks.md`](security-checks.md).

## Status

Accepted 2026-11-21, operator-directed correction (campaign invariant: every
tool's configuration comes from Core; consumers configure nothing by hand).

**Decision owner:** `Quantum-L9/l9-ci-core`. **Related:**
[`security-checks.md`](security-checks.md) (the `gitleaks` check), AGENTS.md
§49.

## The defect

gitleaks keeps one rule per id. The gitleaks step (org-ci.yml's `gitleaks`
check and security.yml, the v1 kernel) appended `[extend] useDefault = true` to
a repository's `.gitleaks.toml` without looking at its rule ids, so a
repository rule whose id is also a gitleaks default rule was silently replaced
by the default. `Enrichment.Inference.Engine` lost four rules this way
(`openai-api-key`, `generic-api-key`, `slack-bot-token`, `private-key`); its
`sk-[a-zA-Z0-9]{20,}` rule caught OpenAI keys the default (which requires the
`T3BlbkFJ` marker) misses. `Cognitive.Engine.Graphs` loses the same four ids.

## Decision

- **The scan config is the Core preset plus an allowlist.** The composer
  writes `[extend] useDefault = true`, the Core `[[rules]]` block, and the
  repository's `[allowlist]` when `.gitleaks.toml` has one. Repository
  `[[rules]]` and `[extend].path` are not copied and do not fail the job.
  gitleaks' defaults stay checksum-pinned and apply through `useDefault`.
  `.gitleaksignore` stays a file gitleaks reads from the tree.
- **Core rules for every repository.** Rules that caught what the defaults
  miss move into Core's preset (`presets/security/.gitleaks.toml`, between its
  "Core rules" markers; every id `l9-`). The gitleaks step embeds the same
  block (a test binds the two) and applies it in every repository, including
  one whose `.gitleaks.toml` still names `openai-api-key`, `generic-api-key`,
  `slack-bot-token`, or `private-key`.
- **Tests.** `tests/workflows/test_gitleaks_core_rules.py`: those four ids
  still produce a scan config, an allowlist is kept, the binding, and per
  Core rule a sample it catches; with a real gitleaks, that the 8.24.3
  defaults alone find nothing in that sample.

## Inventory (default branches, 2026-11-21)

Every repository whose `.gitleaks.toml` could be read (public repositories by
clone; the others are not readable from Core's session):

| Repository | `.gitleaks.toml` | Custom rules |
|---|---|---|
| `Enrichment.Inference.Engine` | own, no `[extend]` | 10 (4 collide) |
| `Cognitive.Engine.Graphs` | own, no `[extend]`, allowlists | 12 (4 collide) |
| `Cursor-Governance` | own, allowlists | 0 |
| `l9-node-template`, `l9-observability-core` | `[extend] useDefault` | 0 |
| `l9-ci-core` | the preset | (Core rules) |
| `l9-ci-sdk`, `Gate_SDK`, `.github` | none | none |

Each custom rule, against gitleaks 8.24.3's defaults:

| Repository | Rule id (line) | Disposition |
|---|---|---|
| EIE | `openai-api-key` (19) | **collides; transplanted** as `l9-openai-api-key` (no marker required) |
| EIE | `perplexity-api-key` | **transplanted** as `l9-perplexity-api-key` (no default) |
| EIE | `generic-api-key` (31) | **collides; transplanted** as `l9-api-key-assignment` (any entropy; quoted literal) |
| EIE | `aws-access-key` | superseded by `aws-access-token` |
| EIE | `slack-bot-token` (52) | **collides; transplanted** as `l9-slack-bot-token` (digit groups of any length) |
| EIE | `postgres-connection-string` | **transplanted** as `l9-postgres-url-password` |
| EIE | `redis-connection-string` | **transplanted** as `l9-redis-url-password` |
| EIE | `private-key` (81) | **collides; transplanted** as `l9-private-key-header` (header alone) |
| EIE | `jwt-token` | **transplanted** as `l9-jwt` (shorter segments than `jwt`) |
| EIE | `sendgrid-api-key` | superseded by `sendgrid-api-token` |
| CEG | `openai-api-key` | collides; superseded (equals the default's second form) |
| CEG | `openai-project-key` | **transplanted** as `l9-openai-project-key` (no marker required) |
| CEG | `generic-api-key` | collides; transplanted (merged into `l9-api-key-assignment`) |
| CEG | `aws-api-key` | superseded by `aws-access-token` |
| CEG | `slack-bot-token` | collides; superseded by the default |
| CEG | `sendgrid-api-key` | superseded by `sendgrid-api-token` |
| CEG | `neo4j-connection` | **transplanted** as `l9-neo4j-url-password` |
| CEG | `neo4j-password-assignment` | **transplanted** as `l9-neo4j-password-assignment` |
| CEG | `redis-connection` | transplanted (merged into `l9-redis-url-password`) |
| CEG | `postgres-connection` | transplanted (merged into `l9-postgres-url-password`) |
| CEG | `private-key` | collides; transplanted (merged into `l9-private-key-header`) |
| CEG | `jwt-token` | transplanted (merged into `l9-jwt`) |

`l9-api-key-assignment` takes EIE's quoted form: CEG's unquoted form matches
identifiers and environment lookups (`api_key = settings_value_from_env`).

`l9-neo4j-password-assignment` carries the first rule-level allowlist: a secret
that is exactly the L9 redaction marker, `***REDACTED-BY-L9-<TAG>***`, is not
a password (l9-ci-core#441). Its value class accepts `*` and `-`, so redacted
evidence files used to fail the scan. Any other value in that slot, a real
password included, is still flagged.

**2026-12-29: a pure shell variable reference is not a literal.** The rule
carries a second allowlist on the secret:
`^\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\})$`. A value that is
entirely `$NAME` or `${NAME}` is skipped.

- **Why.** Core's nightly sink leg for `Quantum-L9/l9-graphiti-memory` failed
  its ratchet every night from 2026-12-26 on gitleaks alert 180:
  `.l9/deployment.yaml:493`, the shell line
  `NEO4J_PASSWORD=$L9_MEMORY_GRAPH_NEO4J_PASSWORD; unset L9_MEMORY_GRAPH_NEO4J_PASSWORD;`.
  The value class accepts `$` and `_` and has no `;`, so the captured secret
  was `$L9_MEMORY_GRAPH_NEO4J_PASSWORD`: the name of another variable.
- **Not allowlisted, deliberately.** Anything that carries more than the one
  name: a default (`${X:-literal}`), a concatenation (`$Xabc123!`, `$A$B`), a
  command substitution (`$(…)`), a `$` followed by a digit or a symbol. A
  reference followed only by letters, digits or `_` (`$VARliteral9`) is one
  name to a shell too, so it is skipped.
- **The braced form.** The value class has no `{`, so today `${NAME}` and
  `${X:-literal}` are not captured by this rule at all. This allowlist does
  not change that; the braced alternative is there so that widening the class
  later does not start flagging `${NAME}`.

The preset, `org-ci.yml`, `security.yml`, `nightly-sink.yml` and the rendered
`promotion-canary.yml` carry the same text
(`tests/workflows/test_gitleaks_core_rules.py` `VariableReferenceTests`).

**2026-12-29: two gitleaks default rules are narrowed, for every repository.**
The Core block now ends with two entries whose ids are gitleaks default ids,
`github-pat` and `generic-api-key`. They are not rules. Each is an id and one
`[[rules.allowlists]]`, and nothing else.

- **How it composes.** With `[extend] useDefault = true`, gitleaks 8.24.3
  merges an entry that reuses a default id into the default rule: a field the
  entry sets replaces the default's, and its allowlists are appended
  (`config/config.go` `extend`; README, "You can extend a particular rule from
  the default config"). An entry with no `regex`, `entropy`, `keywords`,
  `path` or `description` therefore leaves the default rule as it is and only
  adds a way out of it. `BindingTests` fails if either entry gains another
  field, or if a third non-`l9-` id appears.
- **Evidence.** Both shapes were read on the flagged lines by the owners of
  the repositories concerned, after
  [`specs/SINK-FINDINGS-TRIAGE-2026-12-29.md`](specs/SINK-FINDINGS-TRIAGE-2026-12-29.md)
  routed them. Those repositories are not public, so no path, line or value is
  recorded here.
- **`github-pat`: a placeholder token.** Skipped when the secret is exactly
  `ghp_` followed by one alphabet (`a`–`z` or `A`–`Z`) and the ten digits
  (`0`–`9` or `1`–`0`), in order, letters first or digits first: eight
  literal strings, no character class. Still reported: any other 36
  characters, including a token that starts with `abc` or with the whole
  alphabet, the sequence with two characters swapped or one changed, the
  sequence reversed, and the sequence with anything before or after it.
- **`generic-api-key`: a SonarCloud issue key in a register.** Skipped when
  the whole line is an optional list dash, the field name `issue_key`,
  `issue-key`, `issuekey` or `issueKey` (optionally quoted, as in JSON), a
  colon, and a value of exactly `AZ` plus 18 characters of `[A-Za-z0-9_-]`
  (optionally quoted, optional trailing comma). Still reported: the same
  value under `key`, `token`, `secret`, `api_key`, `client_key`,
  `private key`, `KEY` or after `=`; a longer value; a value with another
  prefix; anything else on the line; any 40-character value under
  `issue_key`, `key` or `api_key`.
- **A bare `key` field is deliberately not covered.** The field name in the
  registers concerned is not established from anything readable here, and a
  field named only `key` is where a real 20-character credential could sit.
  An unproven widening does not ship. If a register does use `key`, its
  findings stay reported, which is the safe side; its owner records the
  reviewed ones by fingerprint in `.gitleaksignore`.
- **Where the key shape comes from.** SonarQube's public source
  (`sonar-core`, `UuidGeneratorImpl` and `UuidFactoryImpl`, read at tag
  `9.9.0.65466`): 15 bytes, the first 6 a millisecond timestamp, encoded
  URL-safe base64, which is 20 characters. `AZ` is the first two characters
  for 2024-06-10 to 2026-08-14. SonarCloud's own generator is not public; the
  keys its owners read have this shape. A key issued after 2026-08-14 by the
  same generator starts with `Aa` and is **not** skipped: no such key has
  been shown to be flagged, so the allowlist does not cover it.
- **What is given up.** A value that is exactly 20 characters, starts with
  `AZ`, and stands alone on a line under a field whose name says it is an
  issue key is skipped by `generic-api-key`. A provider-specific rule still
  judges it. Nothing is given up for
  `github-pat`: the eight strings are not tokens.
- **The line target.** The allowlist reads gitleaks' `line`, which begins at
  the newline before the line, hence the leading `\n?`. On the last line of a
  text with no final newline, 8.24.3 takes the whole text as the line; the
  pattern has no multi-line flag, so it then matches nothing and the finding
  is reported. A register whose last line is an issue key with no final
  newline keeps that one finding.
- **Tests.** `PlaceholderTokenTests` and `SonarIssueKeyTests`, on the patterns
  everywhere and, where a gitleaks executable is installed, on real scans:
  the defaults alone report every sample; the preset reports exactly the
  near-misses. The scan step's summary line counts the two entries among its
  "Core rule(s)".

### What the Core rules find today (current trees, with each repository's own allowlists)

`Cognitive.Engine.Graphs` 3, `Cursor-Governance` 5, `Enrichment.Inference.Engine`
3, `l9-ci-sdk` 2, `Gate_SDK` 0, `l9-ci-core` 0: placeholder credentials in
compose files, docs and test fixtures. A pull request is judged on its own
commits, so these surface only nightly (the night they first appear, the
ratchet fails once); a reviewed one is recorded in the repository's
`.gitleaksignore` by fingerprint.

## Consequence for two repositories

`Enrichment.Inference.Engine` and `Cognitive.Engine.Graphs` keep their
`.gitleaks.toml` files. Those `[[rules]]` are not copied, so the four default
ids no longer replace a default and no longer fail the check. The broader
detections live in the Core rules above. Line numbers in the inventory are
EIE's. No consumer edit is required for this to go green.

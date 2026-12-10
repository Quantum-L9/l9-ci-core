# L8-CODEQL-CENTRAL — Core and SDK on the centralized CodeQL/SARIF path

Campaign: `cic-convergence-12-10`. Lane: `L8-CODEQL-CENTRAL` (builder).

Brief-SHA256: UNKNOWN (the brief was an inline CTO ASSIGN with no file of record).

## Objective

Operator disposition CNV-10, verbatim: "Transition Core and SDK to the existing
centralized CodeQL/SARIF path without losing coverage. Demonstrate successful
analysis and SARIF publication."

## Acceptance

1. Coverage map: what GitHub CodeQL default setup analyses on `Quantum-L9/l9-ci-core` and
   `Quantum-L9/l9-ci-sdk`, against what Core's centralized path analyses. Any
   language default setup covers that the central path does not gets the
   minimum configuration at its existing owner.
2. Default setup is off on both repositories.
3. After Core #527 merges and default setup is off, one `nightly-sink.yml`
   dispatch plus Core's analysis on both repositories, cited by run id, showing
   successful analysis and an accepted SARIF upload.

No new scanner. Architecture frozen.

## Coverage map (no gap, so no configuration change)

| | Default setup (REST `code-scanning/default-setup`, 2026-12-10) | Centralized path (`nightly-sink.yml` / `org-ci.yml` CodeQL step) |
|---|---|---|
| Core languages | `actions`, `python` | `actions` (workflow or action files tracked), `python` (`*.py` tracked) |
| SDK languages | `actions`, `python` | same detection: `actions`, `python` |
| Query suite | `extended` (security-extended) | `codeql/<language>-queries:codeql-suites/<language>-security-extended.qls` |
| Threat model | `remote` | CodeQL default (`remote`); no `--threat-model` override |
| Build mode | none (interpreted languages) | `--build-mode=none` |
| Cadence | weekly | nightly (whole tree) plus every pull request, merge group and default-branch push (changed lines) |

Neither repository tracks a JavaScript/TypeScript, Ruby, Java, C# or Rust file
(`git ls-files` at `main`: 0 matches). Had any been present, the central
detection list would have picked it up, and default setup did not cover any of
them. The centralized path is therefore a superset of default setup in cadence
and equal in languages, suite and threat model. No CodeQL configuration file is
added or changed by this lane.

## Why default setup must go off

From the nightly sink, run 48508904847 (schedule, Core `8380b29`), job
`Nightly Quantum-L9/l9-ci-sdk` (149021851969): CodeQL analysed both
languages, then
`nightly sink: code scanning rejected upload 848b7142-f477-11f1-8eff-f472681d5820: ['CodeQL analyses from advanced configurations cannot be processed when the default setup is enabled']`.
The Core job in the same run failed the same way. This is documented
behaviour (`docs/codeql-check.md`, "Default setup"; migration step (c)).

## Blocker: default setup is enforced at the organization

Both repositories carry the organization security configuration
`Quantum-L9-org-config-1` (id 283447, `target_type: organization`,
`enforcement: enforced`, `code_scanning_default_setup: enabled`). Under an
enforced configuration a repository-level `PATCH .../code-scanning/default-setup`
cannot turn default setup off. Changing an organization security configuration
is operator-reserved, and this session's credential also cannot list
code-scanning analyses (`GET .../code-scanning/analyses` → HTTP 403
"Resource not accessible by integration").

Operator action (one item, scoped to the two repositories so that no other
repository loses default-setup coverage it may still depend on): in
<https://github.com/organizations/Quantum-L9/settings/security_products>,
apply a configuration whose CodeQL analysis is "Not set" (or detach the
configuration) to `l9-ci-core` and `l9-ci-sdk` only. Then, on each repository,
go to Settings → Code security → Code scanning → CodeQL analysis → "⋯" →
Disable CodeQL, or `PATCH /repos/Quantum-L9/<repo>/code-scanning/default-setup`
with `state=not-configured`. Afterwards `GET .../code-scanning/default-setup`
must read `"state":"not-configured"` on both.

## Demonstration

| Step | Run id | Result |
|---|---|---|
| default setup off, Core | — | not done: `GET .../code-scanning/default-setup` reads `configured` (2026-12-10 20:20Z) |
| default setup off, SDK | — | not done: same, `configured` |
| Core #527 merged | — | merged |
| `nightly-sink.yml` dispatch on Core `main` `a303ebb`, `repository=Quantum-L9/l9-ci-core` | 48632251921, job 149459136833 | CodeQL analysed (`CodeQL head python: analyzed`, actions likewise). Publish refused the CodeQL uploads: `code scanning rejected upload 16633eb4-…: ['CodeQL analyses from advanced configurations cannot be processed when the default setup is enabled']` (`codeql-actions`, `codeql-python`) |
| `nightly-sink.yml` dispatch on Core `main` `a303ebb`, `repository=Quantum-L9/l9-ci-sdk` | 48632258299, job 149462283129 | same: analysed, then `code scanning rejected upload 870b1d94-…` for `codeql-actions` and `codeql-python`, same reason |
| code-scanning analyses list shows the accepted CodeQL categories | — | UNVERIFIED: the proxy returns HTTP 403 on `code-scanning/analyses`. Pages to check: <https://github.com/Quantum-L9/l9-ci-core/security/code-scanning?query=tool%3ACodeQL> and <https://github.com/Quantum-L9/l9-ci-sdk/security/code-scanning?query=tool%3ACodeQL>; also whether the non-CodeQL categories of runs 48632251921 / 48632258299 were accepted (Core #527 publishes them before the CodeQL refusal) |

Analysis on the centralized path is demonstrated on both repositories. SARIF
publication for CodeQL stays blocked until default setup is off. The enforcing
configuration is at
<https://github.com/organizations/Quantum-L9/settings/security_products/configurations/edit/283447>
(`Quantum-L9-org-config-1`, enforced). Re-dispatching the same two runs after
that change is the remaining proof step.

## Decisions resolved without escalation (L9-AUTONOMY-001)

- No configuration change: the evidence shows equal language, suite and
  threat-model coverage, so adding config would be construction without a
  defect.
- The blocker is scoped to the two repositories, not the organization
  configuration as a whole: CNV-10 names only Core and SDK, and other
  repositories on the same configuration are outside this lane.

## Escalations

- CTO-BLOCKER: the organization-enforced default setup (operator-reserved
  organization setting). The attempted repository-level switch was also
  refused by this session's permission policy.

## Foundation semantics applied

- L9-UNKNOWN-001: the Brief-SHA256 and the acceptance of an upload stay
  UNKNOWN until evidence exists. No run is cited before it has run.
- L9-AUTH-001/002: the session's ability to call a settings endpoint does not
  confer authority over an organization-enforced configuration.

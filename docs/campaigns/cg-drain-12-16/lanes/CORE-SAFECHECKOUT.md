# CORE-SAFECHECKOUT: one Core-owned guarded checkout for caller-chosen revisions

- **Lane repository:** Quantum-L9/l9-ci-core (write). Every consumer is read-only here.
- **Base:** `main` @ `f8bfee12`. Independent of the CORE-SONAR stack (CTO answer, 2026-12-18).
- **Mode:** coding-agent, `l9.projection/coding-agent-execution@1`.
- **Boundary (CTO, Founder-approved scope):** fix in code. No alert is dismissed, waived or
  renamed, and no CodeQL exclusion is added. Core merges stay on the Founder's hold.

## Defect class

The 2026-12-18 nightly ratchet (run 50260341707) failed on new CodeQL
`actions/untrusted-checkout` alerts in four repositories:

| Repository | Alerts | Workflow |
|---|---|---|
| Enrichment.Inference.Engine | #2069–2074 | `accept-gate-seam.yml`, `accept-eie-ceg.yml` |
| Constellation.Gate | #22–24 | `accept-node-seam.yml` |
| l9-constellation-topology | #60–61 | `compile.yml` |
| Cognitive.Engine.Graphs | 1323 | same class |

In each case a `workflow_call` workflow passes a revision its caller chose to
`actions/checkout` `ref:`, then runs that code with a read token. EIE and Gate
already put a proof step in front of the checkout (`ref: ${{ steps.trusted_*.outputs.* }}`)
and are still flagged.

That follows from the query itself, read at `github/codeql` `main`:

- `UntrustedCheckoutMedium.ql` selects `PRHeadCheckoutStep` in a non-privileged
  context, and has no guard or sanitizer concept.
- `ActionsSHACheckout` and `ActionsMutableRefCheckout` are taint flows into
  `actions/checkout`'s `ref` or `repository` argument. Sources include
  pull-request head expressions, and a reusable workflow's inputs carry its
  callers' arguments.
- Taint follows the value through `$GITHUB_OUTPUT` into
  `steps.<id>.outputs.*`. A `gh` command in the proof step is a source of its
  own (`GhCLICommandSource`).

So a proof that hands its answer to `actions/checkout` cannot make the alert
go away, however correct the proof is. The check and the checkout have to be
one trusted unit.

## Fix

`.github/actions/trusted-checkout` is a composite action with one step,
`trusted_checkout.py`. Inputs reach it only through `env`. It checks the
revision first and runs git only after the check passes.

A revision is trusted when one of these holds:

| Proof | Rule |
|---|---|
| `run-commit` | `repository` is this run's `GITHUB_REPOSITORY` and `ref` equals `GITHUB_SHA`: the code that already loaded this workflow (a PR proof passes it). `allow-run-commit: false` turns it off. |
| `default-branch:identical` / `default-branch:behind` | `GET repos/{repo}` names the default branch, and `GET repos/{repo}/compare/{default}...{sha}` reports `identical` or `behind`. The commit then went through the branch's protection. |
| `tag:<name>` | The ref is a tag name matching an `admitted-tags` glob. It resolves, following annotated tags, to the commit that is checked out. `*` and `**` are refused. |

These all fail closed before any git command runs:

- a short, uppercase or over-long SHA;
- a branch name, `refs/...` or `refs/pull/*`;
- a non-admitted tag;
- a compare status of `ahead`, `diverged`, empty or anything else;
- any API error.

After a proof passes, git fetches the proven SHA (`--no-tags`, `--depth`), never
the raw input, and the checked-out `HEAD` must equal it. The token is popped
from the environment. It reaches the API as a header, and git only as a
per-command `http.https://github.com/.extraheader` (checkout-external's
pattern). It never appears in argv, a remote URL or a later step.

Outputs: `sha`, `proof`, `path`.

Topology #177 is the source of this design: that PR proves the caller-chosen
Topology revision before checkout. This action generalizes that proof to any
repository, ref and default branch, and adds admitted tags. Its `run-commit`
rule is the same one #177 added for the PR proof.

## Why CodeQL stays silent, and why that is not suppression

The query's sinks are `actions/checkout`'s `ref` and `repository`, and
`git fetch`, `git pull` or `gh pr checkout` commands written in a `run:` script.
A workflow that uses this action contains none of them:

- the only checkout is the proven fetch inside trusted Core code;
- a consumer that pins the action remotely gives CodeQL nothing to resolve;
- the consumer fixture resolves the action by local path, so CodeQL analyzes
  through the composite, and still finds no sink.

The guard is real: an untrusted ref never reaches git.

## Consumer fixture

`.github/workflows/trusted-checkout-consumer-fixture.yml` is a `workflow_call`
workflow that nothing calls, with `permissions: contents: read`. It has the
flagged shape: it checks out this repository at
`github.event.pull_request.head.sha || github.sha` and Constellation.Gate at a
caller input, both through `./.github/actions/trusted-checkout`.

The evidence is this repository's own CodeQL actions scan of the fixture on the
pull request. It is recorded in the PR description. Local CodeQL is not run
(CTO directive).

## Tests

`tests/actions/test_trusted_checkout.py`:

- **Refused:** an untrusted ref, for each refusal case above. Each refusal runs
  no git and writes no output.
- **Accepted:** a ref on the default branch (`identical`, `behind`, with the
  default branch read from the API, not assumed), the run's own commit with no
  API call, and an admitted annotated tag.
- **Checkout:**
  - only the proven SHA is fetched;
  - the token stays out of argv and out of every command except the fetch;
  - a HEAD mismatch fails;
  - an existing destination is never overwritten.
- **Action contract:** no `uses:`, inputs only through env, outputs from the
  proving step.
- **Fixture contract:** `workflow_call` only and read-only. Every checkout goes
  through the action. It feeds the sources CodeQL tracks, and no `run:` step
  runs git or gh on a caller ref.

The module is registered in `self-ci.yml` (Unit tests) and
`tests/workflows/test_self_ci_gating.py`. The fixture is added to the exact
workflow inventory in `tests/workflows/test_phase_scope.py`.

## Adoption (next lanes, not this PR)

The CTO sends the EIE and Gate mesh lanes. Each replaces its proof step plus
`actions/checkout` with
`Quantum-L9/l9-ci-core/.github/actions/trusted-checkout@<sha>`, using the same
`repository`, `ref` and `path`. Topology and CEG follow the same way.

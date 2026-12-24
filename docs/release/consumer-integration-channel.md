# Optional Cognitive Runtime Integration Channel

`refs/tags/v2` is a **mutable compatibility tag**, not an immutable Core
release and never the organization CI runtime. The organization-required
workflow remains `Quantum-L9/l9-ci-core/.github/workflows/org-ci.yml` selected
from Core `main` by the GitHub organization ruleset. An exact Core release
remains an immutable `vMAJOR.MINOR.PATCH` audit anchor.

The tag has one narrowly bounded integration use in addition to
`install-consumer-ci@v2`: the workflows listed in `.l9/release-plane.yaml`
(`core_release.optional_integration_channel.consumers`) may reference exactly
the Core surfaces their entry permits. An organization repository's
`.github/workflows/l9-release.yml` needs no entry while it pins only
`analyze-semgrep.yml` and `container-release`, by full SHA
(`standard_release_workflow` in the same block). No other repository, workflow,
or Core surface is authorized by this channel. The first four release workflows
it listed:

| Repository | Workflow |
|---|---|
| `Quantum-L9/l9-cognitive-runtime` | `.github/workflows/release-staging.yml` |
| `Quantum-L9/l9-state` | `.github/workflows/l9-release.yml` |
| `Quantum-L9/l9-graphiti-memory` | `.github/workflows/release-container.yml` |
| `Quantum-L9/Constellation.Gate` | `.github/workflows/l9-release.yml` |

Listing a workflow changes no pin and no consumer repository by itself. It lets
the binding engine move the pins the workflow already carries
(`docs/CONVERGENCE.md`).

## Required sequence

The Core change must first pass the full repository gate. After it is merged to
Core `main` and Core's own pins have advanced to it, the binding engine moves
`v2` forward to that qualified commit (AGENTS.md §86).
`tools/publish_consumer_ci_tag.sh` stays for an emergency and prints the
previous SHA, to be recorded before the push. A consumer's own pin change that
arrives as a pull request needs that consumer's green checks. Where the
consumer's `main` accepts the engine's direct commit, none is opened
(`safeguards` in `.l9/release-plane.yaml`). A tag move never makes a consumer
change mergeable by itself.

Every Cognitive Runtime release still records a full source revision in the
deployment pack and releases only an immutable container-image digest. The
mutable integration reference is therefore not release evidence.

## Prohibitions

The `v2` channel is never an organization required workflow, never an exact
Core release alias, never a permission to select arbitrary Core revisions, and
never a substitute for a reviewed Core or Cognitive Runtime change. Do not use
`@main` in a reusable workflow reference.

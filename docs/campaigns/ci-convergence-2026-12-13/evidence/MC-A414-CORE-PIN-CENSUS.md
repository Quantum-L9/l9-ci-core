# MC-A414: Core pin census and organization-default coverage (2026-12-16)

Lane ORG-DEFAULT BINDINGS (MC-A414). This census replaces the uncommitted "61-surface" table, which is not in
any repository this lane could read. It is regenerated from GitHub, not from memory.

## Method (reproducible)

[`core-pin-census.sh`](core-pin-census.sh) runs a GitHub code search for workflow files that reference
`Quantum-L9/l9-ci-core/` across `org:Quantum-L9`. It reads each file whole at its default-branch head
(REST contents, or the public raw file) and extracts every `Quantum-L9/l9-ci-core/<surface>@<ref>` line.
Output: [`core-pin-census-2026-12-16.tsv`](core-pin-census-2026-12-16.tsv) (repository, default branch,
head SHA, workflow, line, surface, ref).

## Counts

| Scope | Workflow files | Core pin lines |
|---|---:|---:|
| Whole organization | 36 | 175 |
| Core itself (`l9-ci-core`) | 10 | 99 |
| Consumers (13 repositories) | 26 | 76 (75 real, plus 1 `...@...` placeholder in l9-dependency-template) |

The consumer pins fall into three families:

* **Release callers** (`analyze-semgrep.yml` + `container-release`), on the release plane: Gate, State,
  l9-graphiti-memory and l9-cognitive-runtime. Cognitive.Engine.Graphs and Enrichment.Inference.Engine
  carry the same two pins in `l9-release.yml` but are not on the release plane yet (queued CEG/EIE entries),
  and both also pin `install-consumer-ci` (CEG `@v2`, EIE `@ff4d6c9a`) outside it.
* **Engine callers** (`binding-converge.yml`, `release-runner.yml`, `settings-runner.yml`): l9-repo-template.
* **Analysis callers** (`provision-sdk`, `invoke-sdk`, `resolve-governance`, `route-artifacts`,
  `validate-bundle`, `build-artifact-manifest`, `publish-analysis.yml`): DeckhouseOdoo, igorbot,
  infisical-config, l9-dependency-template, l9-pr-repair and LLM-Router. These are not on the release
  plane, so core-ref neither derives nor moves them. Admitting them is a release-plane decision.

## Coverage under the organization defaults

The defaults ([`.l9/binding-defaults.yaml`](../../../../.l9/binding-defaults.yaml)) derive two kinds of
binding:

* **core-ref**, for every (repository, workflow) pair the release plane admits;
* **library**, for `constellation-node-sdk` (Gate_SDK, channel v1) and `l9-graphite-memory`
  (l9-graphiti-memory, channel v3), wherever a repository's root `uv.lock` resolves that package.

| Repository | Declares `.l9/bindings.yaml` | Derived by default | Net effect |
|---|---|---|---|
| IdeaOS | no | gate-sdk (uv.lock) | **covered with zero per-repo config** |
| l9-state | yes (core only) | gate-sdk (uv.lock `==1.3.4`, PyPI) | gate-sdk added beside the declared core |
| l9-graphiti-memory | yes (core only) | gate-sdk, if its uv.lock resolves it (local clone at e1cfb83: git tag v1.0.1) | gate-sdk added |
| Mack-5.0 | yes (private, not read) | gate-sdk, graphite-memory (uv.lock) | added unless it declares the same id or edge |
| Cognitive.Engine.Graphs, Enrichment.Inference.Engine | yes (gate-sdk) | gate-sdk | declared binding wins, nothing changes |
| Constellation.Gate, l9-state, l9-cognitive-runtime, l9-graphiti-memory, l9-repo-template | yes (core / core-ref) | core-ref per admitted pair | declared binding wins (same edge), nothing changes |
| L9-Ops-MCP | no | nothing | no Core pin, no Gate SDK and no memory dependency at f88bcbc2 |

A refresh that cannot move a pin (an exact `==` or `tag=` pin in `pyproject.toml`) fails closed as
"the refresh produced no change". That shows where a consumer still pins by hand.

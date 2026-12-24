# Python lint is a central check on every pull request (2026-12-22)

A decision record, kept outside `docs/adr/` like
[`biome-check.md`](biome-check.md).

## Status

Founder decision, 2026-12-22: "lint should be done on every pr not nightly it's
fast and a must including simple ruff checks that are cheap", and it is turned on
"UPSTREAM in core though so all downstream consumers benefit". Built, and
**not active**: a Core workflow reaches another repository only through the
organization ruleset (below), which is the founder's to change.

**Decision owner:** `Quantum-L9/l9-ci-core`. Campaign CI-SELECTIVE-REUSE-01,
lane N-5.

## The check

`.github/workflows/org-python-lint.yml`, one job, check name
`Python lint (central Core)`, on `pull_request` and `merge_group`,
`contents: read`. It is apart from `org-ci.yml` so it can be required by itself.
It needs no `.l9/repo-workflow.json`. JS, TS and JSON stay with Biome.

| Question | Answer |
|---|---|
| Which files | the `.py` and `.pyi` files the change adds or edits, against the first parent of GitHub's merge commit (a pull request) or `merge_group.base_sha`; never the root `docs/` (AGENTS.md §67) |
| When the whole tree | the change moves a `ruff.toml`, a `[tool.ruff]` table or the Ruff pin |
| Which Ruff | the repository's exact pin, first found in `requirements-ci.txt`, `uv.lock`, another requirements file, `pyproject.toml`, `Repo.mk`, `.pre-commit-config.yaml`; else Core's `toolchain-lock.json` |
| Which configuration | the repository's own; a file no Ruff configuration covers gets `presets/python-tooling/ruff.toml` |
| What it runs | `ruff check --no-fix` and `ruff format --check`, on the files Ruff itself says it covers |
| No Python in the change | a pass that says "not applicable", with nothing installed |

A finding is annotated at its file and line and fails the check. So does
anything that keeps it from judging: a base that is not a commit or cannot be
fetched, a configuration Ruff reads and cannot parse, a file name Ruff's output
cannot carry, a Ruff that does not install, or an exit code that contradicts
Ruff's output. The verdict counts the files Ruff judged and names how many the
configuration excludes. No repository code runs: files are read
as text, and Ruff is a static binary.

Ruff comes from PyPI, accepted only at a sha256 recorded in
`.github/actions/run-python-lint/ruff-hashes.json` or, for a version not recorded
there, in the repository's own `uv.lock`. A pin in neither fails and names the
fix: `python3 .github/actions/run-python-lint/python_lint.py refresh`, committed
here. Notebooks are not judged.

## Preflight (read-only, 2026-12-22)

The script judged the last 25 first-parent changes (fewer where a repository has
fewer) on the default branch of 39 repositories: 762 changes, none undecidable.
The script took 3.3 s at most and 1.3 s at the 95th percentile, the Ruff install
included; the runner's start and the checkout come on top.

| Repository | Changes with Python | Would fail | Why |
|---|---|---|---|
| .github | 12 | 12 | no Ruff configuration, so Core's preset: E731, E402, B007, UP017, B905, and a tree formatted to width 88, not the preset's 100 |
| l9-constellation-ingest | 7 | 7 | files not formatted under its own configuration |
| l9-dependency-template | 5 | 4 | lint and format, its own configuration |
| LLM-Router | 1 | 1 | one unformatted file, Core's preset |
| l9-devpack-compiler | 1 | 1 | lint and format, Core's preset |
| l9-node-chain-of-search | 1 | 1 | lint and format, Core's preset |
| l9-conformance | 16 | 1 | the change that first configured Ruff left one finding elsewhere |
| l9-pr-repair | 12 | 1 | a Ruff bump, 0.16.6 to 0.17.6: eight new findings in the tree |

Quantum-L9/.github#446 and Quantum-L9/l9-constellation-ingest#14 clear the first
two; merge both before activation. The next four stay red on a next change to
their Python files until they are cleaned. The last two were one-off. Every other repository read would have passed
each change: Cognitive.Engine.Graphs, Constellation.Gate, Cursor-Governance,
Enrichment.Inference.Engine, Gate_SDK, IdeaOS, Mack-5.0, l9-assurance,
l9-ci-core, l9-ci-debt-intelligence, l9-ci-debt-lsp, l9-ci-debt-resolver,
l9-ci-sdk, l9-cognitive-runtime, l9-constellation-topology, l9-deploy,
l9-feedback-gateway, l9-graphiti-memory, l9-harness, l9-node-template,
l9-observability-core, l9-repo-template, l9-semantic-compiler-engine and l9-state.
SEO-Bot, Website-Bot, infisical-config, l9-command-center, l9-meta-injector and
venture-forge-toolbox changed no Python, and IB-IdentityOS has a single commit,
so nothing was judged there.

Not read (no access from the session that ran this): every other organization
repository, among them L9-Ops-MCP, l9-wip, Quantum-Website-Cursor and
SplitWisely.ai.

A Dependabot bump of Ruff is judged on the whole tree, so it fails when the new
version finds something. That is the decision's intent: the bump carries its fixes.

## Before activation: how a later change to this check is tried

The workflow and its action run from Core `main`, so once
the ruleset lists them a Core merge that edits `python_lint.py`,
`ruff-hashes.json`, the preset or the lock's `ruff` changes the verdict everywhere
at once, and the promotion canary watches none of them (it renders `org-ci.yml`
only).

**The canary learns this check first.** Chosen on 2026-12-23 while remediating audit
finding F-749-4; it is not a founder decision, and the founder can choose otherwise.
Until the canary does, the ruleset does not list the workflow. The canary runs the changed script and
the base's on the canary repositories' latest changes, and fails when only the changed
one fails. That is its own pull request, and its watched paths include the workflow,
`run-python-lint/`, the Ruff preset and the lock's `ruff`.

The other choice is to record in `AGENTS.md` that the check goes live at merge
without a canary. Activation is the founder's change either way.

## Activation (founder)

Organization → Settings → Rules → Rulesets → a ruleset that targets the default
branches → "Require workflows to pass before merging" → add
`Quantum-L9/l9-ci-core`, `.github/workflows/org-python-lint.yml`, branch `main`.
The same as a rule in the API's form:

```json
{
  "type": "workflows",
  "parameters": {
    "do_not_enforce_on_create": true,
    "workflows": [
      {
        "repository_id": 1285564308,
        "path": ".github/workflows/org-python-lint.yml",
        "ref": "refs/heads/main"
      }
    ]
  }
}
```

It needs this file on Core `main` first. It adds no `required_status_checks`
entry: the workflow rule both runs the check and requires it. Not proven until a
ruleset runs it in another repository: that `$/` (AGENTS.md §58) resolves to Core
there, as GitHub documents. A first rule that targets one repository proves it.

Until activation it runs on Core's own pull requests only, beside the Ruff in
`make check` (AGENTS.md §90). A repository's own
lint steps stay as they are.

Tests: `tests/actions/test_run_python_lint.py`.

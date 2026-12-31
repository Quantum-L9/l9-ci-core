# Consumer lint + test workflow

Generic ruff / mypy / pytest versions are **Core-owned**. Callers install them
with the composite action; they do not copy pin files and Dependabot does not
bump those packages.

```yaml
- uses: Quantum-L9/l9-ci-core/.github/actions/install-consumer-ci@v2
```

`@v2` is a floating compatibility tag. The binding engine moves it forward to
the revision Core's own pins have qualified. It is **not** a Core release alias
(Core releases never move it, see `.l9/release-plane.yaml`) and it is **not**
a governed organization-enforcement path (that is Core `main` via the
organization ruleset). Its normal consumer use is the installer; the only
other authorized use is by the workflows listed in `.l9/release-plane.yaml`, see
[`docs/release/consumer-integration-channel.md`](release/consumer-integration-channel.md).
Never `@main`.

Authority files in Core:

- `.github/actions/install-consumer-ci/toolchain-lock.json` — **the** organization
  toolchain-version authority: `ruff`, `mypy`, `pytest`, `pytest-xdist`, `biome`, `semgrep`,
  `python`, `pre-commit`, `pip`, `bandit`, `gitleaks`, `pip-audit`, `uv`. Every
  other Core copy of a version is bound to it by a test.
- `.github/actions/install-consumer-ci/requirements-consumer-ci.txt` (pip,
  pre-commit, ruff, mypy, pytest, pytest-xdist, uv installer pins; test-bound copy)
- `presets/typescript/biome.json` `$schema` (the locked consumer Biome
  contract stamped by `presets/typescript/stamp.sh`; test-bound copy)
- `.github/actions/install-semgrep/locks/semgrep-<v>.txt` and
  `.github/actions/install-biome/locks/biome-<v>.json` (hash/digest locks for the
  bytes of the locked version)
- `.github/actions/install-consumer-ci/core-owned-tools.json`
  (`l9.core-owned-tools/v1`) — the **version-free** list of Core-owned tools and
  their dependency identifiers per Dependabot ecosystem (`pip`, `uv`,
  `pre-commit` repository URLs, `npm`). `Quantum-L9/.github` reads it from
  Core `main` at this path to render consumer Dependabot ignore rules.
  Ecosystem `pre-commit` identifiers are repository URLs exactly as written in
  `.pre-commit-config.yaml`; how Dependabot matches them is for the renderer to
  verify.

Repository-owned **config** (`ruff.toml`, `[tool.mypy]`, `biome.json` extras)
stays in the consumer. Versions do not.

## Formatter/linter ownership

Exactly one formatter owns each language; a second formatter for the same
language produces a diff that churns on every save.

| Languages | Owner | How |
|---|---|---|
| `javascript`, `typescript`, `json`, `jsonc` | **Biome** | Core-owned: `install-biome` (digest-locked binary at the lock's version) then `run-biome-check` (`biome ci --reporter=github`, advisory) |
| `python` | **ruff** | `ruff check` + `ruff format --check` after `install-consumer-ci@v2` |

No Core surface calls the SDK reusable workflow `l9-biome-scan.yml`: the
copy-first preset and starter callers were retired on 2026-10-22
(`AGENTS.md` §15). The organization workflow runs Core's own Biome check.

## Toolchain alignment (advisory)

`check-toolchain-alignment` reads the consumer checkout and classifies each
declaration of a lock-owned tool as `exact_match`, `exact_drift`,
`range_admits_lock`, `range_excludes_lock`, `range_admits_older`, `unpinned`, or
`unparseable`. Drift (`exact_drift`, `range_excludes_lock`,
`range_admits_older`) is one warning at `file:line` and a row in the summary, from
org-ci.yml's "Report toolchain alignment (advisory)" step; `unpinned` and
`unparseable` are notices. It never fails the required check. Toolchain drift is housekeeping (operator decision
2026-11-20: only checks that protect working or secure code block a merge), so
it is fixed as debt. The report is `l9.toolchain-alignment/v1` JSON at
`.l9/runtime/toolchain-alignment.json`. Surfaces read:

| Surface | Tools |
|---|---|
| `pyproject.toml` dependencies, optional dependencies, dependency groups | every `pip` name in `core-owned-tools.json` |
| `pyproject.toml` `requires-python`, `.python-version` | `python` (a `requires-python` that admits a minor older than the lock is `range_admits_older`) |
| `uv.lock` | every `pip` name |
| `*requirements*.txt`, `*-bootstrap.txt` (to depth three, not `.venv`/vendored trees) | every `pip` name, `uv` |
| `.pre-commit-config.yaml` `rev` | every `pre-commit` repository URL |
| `biome.json`/`biome.jsonc` `$schema`, `package.json` `@biomejs/biome` | `biome` |
| workflow `python-version` / `PYTHON_VERSION` literals | `python` |
| workflow `pip install name==x` | every `pip` name |
| workflow setup-uv `version`, `UV_VERSION` | `uv` |
| workflow `GITLEAKS_VERSION`, gitleaks release-download URLs | `gitleaks` |

Core applies the same scanner to itself and fails on anything but
`exact_match`/`range_admits_lock`
(`tests/governance/test_core_toolchain_alignment.py`): every Core-internal pin
of a lock-owned tool equals the lock.

Both steps run in the organization workflow (`org-ci.yml`, job `analyze`,
whose check name is `entrypoint.required_check.name` in
`.l9/org-runtime-contract.yaml`) for every governed repository: the alignment report
right after the consumer checkout, and the Biome check (install skipped when
the root has no `biome.json`/`biome.jsonc`) after language detection. Their
results appear in the job summary; alignment drift never fails the job.

## Bumping a tool version

1. One human pin-file PR in Core edits `toolchain-lock.json` and every bound
   copy (the tests fail until all move together), plus a new
   `install-semgrep` / `install-biome` lock file where the bytes change.
2. Merge to `main`: production for `org-ci.yml` on the next governed event.
3. Once Core's own pins have advanced to it, the binding engine moves `v2` for
   `install-consumer-ci@v2` users. `tools/publish_consumer_ci_tag.sh` is the
   emergency way; it prints the push for a human.

There is deliberately no Dependabot entry for the lock: Dependabot updates
manifests and lock files of supported package ecosystems and `uses:` action
references, not a JSON version map or digest locks.

The lock-bump path, end to end:

4. The advisory alignment report in the required check then warns on every
   consumer declaration that still names the old version (`exact_drift`,
   `range_excludes_lock`) at `file:line`; owners bring those declarations to
   the lock. Changing `align.py` itself reaches consumers only through the next
   AGENTS.md §16 pin advance of `org-ci.yml`.
5. A consumer found **ahead** of the lock is not brought down by default: when
   the newer release is unyanked and past Dependabot's 7-day cooldown, the lock
   bumps through steps 1–3, and the consumer is then aligned.
6. Dependabot never proposes a lock-owned tool. Consumers get the ignores from
   the `Quantum-L9/.github` renderer (`ops/render-dependabot.js`, ADR 0019),
   which reads `core-owned-tools.json`. Core is `self_governed` there and
   receives no rendered file, so Core's own `.github/dependabot.yml` carries
   the same ignores by hand, bound to `core-owned-tools.json` by
   `tests/governance/test_dependabot_core_owned_tools.py`.

## Consumer type-check contract (Python / mypy)

- **Required, blocking.** Run mypy as a plain step with no fail-open suffix;
  the organization workflow executes it through the repository's own
  `make check` leaf (`Repo.mk` → `repo-check`) once the repository declares
  the Repository Execution V2 contract (`docs/ACTIVATION.md`).
- **Repository-owned configuration.** No global `--ignore-missing-imports`.
- **Pydantic is opt-in** in the consumer's own mypy config.
- **Versions** come from the installer action, not Dependabot, not a copied pin file.

## Adopt it

1. Call the installer from your existing lint job (or from `Repo.mk`'s
   `repo-setup` leaf); the retired copy-first templates are not distributed.
2. Keep repository-owned knobs (`SOURCE_DIR`, `TEST_DIR`, coverage threshold)
   in the repository's own workflow or `Repo.mk`.
3. Do not add `requirements-consumer-ci.txt` to the consumer.

## Declare nothing (uv consumers)

A Core bump reaches a consumer with no edit in the consumer only when the
consumer names no Core-owned version anywhere. For a `uv.lock` consumer:

1. **No Core tool in any dependency group.** `pip`, `pre-commit`, `ruff`,
   `mypy`, `pytest` and `semgrep` appear in no `[project]` or
   `[dependency-groups]` list.
2. **Keep them out of the lock.** Some still arrive transitively (pytest
   plugins require `pytest`; `pip-audit` requires `pip`), and a transitive
   copy is locked at whatever version resolved, which is drift the next time
   Core moves. List every Core-owned pip tool in
   `[tool.uv] exclude-dependencies` (uv 0.13+), which removes it from every
   requirement in the resolution. The list names packages, never versions.
3. **Install them from Core.** After `uv sync --locked --inexact`, install the
   pin file at the `v2` tag into the same environment, refusing any line that
   is not `name==version`: either `install-consumer-ci@v2` in a workflow, or
   a fetch of
   `https://raw.githubusercontent.com/Quantum-L9/l9-ci-core/v2/.github/actions/install-consumer-ci/requirements-consumer-ci.txt`
   from the repository's own setup script (`Repo.mk` `repo-setup` runs where
   no action can be called). `--inexact` keeps a later sync from removing them.
4. **pre-commit hooks run the installed tools.** Ruff and mypy hooks are
   `repo: local`, `language: system`, so no hook `rev` repeats a version.

`check-toolchain-alignment` then finds no declaration (status
`not_applicable` for these tools), and a Core pin-file PR plus the `v2` move
is the whole bump.

### pytest-xdist (2026-12-29)

`pytest-xdist` is Core-owned at the lock's version, 3.9.0, and the installer
installs it beside `pytest`. Installing it changes no run: Core passes `-n` in
no step and no stamped `pytest.ini` does, so a suite stays serial until its
own `Repo.mk` asks for workers. It is there so that a serial suite can be made
parallel without declaring a version. l9-semantic-compiler-engine's suite is
serial: 27 to 61 minutes in the nightly, and stopped at the 120 s ceiling on
every pull request from 2026-12-25 to 2026-12-29.

Four repositories declare it themselves today (Cursor-Governance,
Cognitive.Engine.Graphs, Enrichment.Inference.Engine, l9-assurance); each
locks 3.9.0, so the advisory alignment report shows a match or an admitting
range, never drift. Nothing fails on a declaration. To follow the rules above
a repository drops its own entry and adds `pytest-xdist` to
`exclude-dependencies`; until then a repository that checks itself against
Core's list (Cognitive.Engine.Graphs' advisory `Core Toolchain` job) reports
its own declaration. A stamped `requirements-ci.txt` gains the line at the
next stamp; until then the stamp check warns that the file is behind Core.

### Semgrep (declare nothing)

The installer installs Semgrep by default (`semgrep: "false"` skips it), so a
consumer job that runs Semgrep gets it from the same action, never by name:

```yaml
- uses: actions/setup-python@<sha>   # CPython 3.12: the lock is built for it
  with:
    python-version: "3.12"
- id: core
  uses: Quantum-L9/l9-ci-core/.github/actions/install-consumer-ci@v2
- run: semgrep scan --config .semgrep/ --error --metrics=off
```

The version is `toolchain-lock.json`'s `semgrep` from the same Core revision;
the closure installs from `install-semgrep/locks/semgrep-<version>.txt` with
`--require-hashes`, and the installed version is verified. Outputs:
`semgrep-executable`, `semgrep-version`. No `pip install semgrep`, no
`semgrep/semgrep` or `returntocorp/*` image or action, and no version input:
those are copies of a Core decision that drift. Repository-owned rules
(`.semgrep/`) stay in the consumer; the organization ruleset run stays the
SDK's (`invoke-sdk` `semgrep-run`).

## Pairing with the analysis pipeline

Pin Core analysis workflows by immutable SHA (never `@main`) unless the
repository and workflow exactly match the bounded optional integration channel
in `.l9/release-plane.yaml`. The installer tag `@v2` is otherwise independent
of the analysis SHA.

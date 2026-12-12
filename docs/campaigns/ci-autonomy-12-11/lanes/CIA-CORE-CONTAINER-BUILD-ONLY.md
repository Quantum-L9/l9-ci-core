# CIA-CORE-CONTAINER-BUILD-ONLY — container-release builds without publishing

Campaign `ci-autonomy-12-11`, lane `CIA-CORE-CONTAINER-BUILD-ONLY` (Campaign B row 9), assignment `M-ASN-CI-217`.

Why: l9-state row 9 (locked image install) cannot be proven in a sandbox (the Gate SDK git fetch fails behind
the TLS proxy), and its only build path is `l9-release.yml`, which needs a `v*` tag and runs Core's
container-release, which pushes to GHCR and dispatches l9-deploy.

Shape found: Core's container-release is the composite action `.github/actions/container-release`, not a reusable
workflow; l9-state calls it from its own job after generating the Docker context (State's `Dockerfile` is generated,
not committed). The input therefore goes on the action, and the caller's own `workflow_dispatch` (or `workflow_call`)
job runs it at any ref: a Core-side workflow could neither run State's context generation first nor read a private
repository with Core's token.

## SPEC

- The existing action gains `build-only` (default `"false"`, not required); existing callers are unchanged (test). A
  value other than exactly `true` or `false` fails before any step runs (test).
- `build-only: "true"` builds the given context with `docker buildx build ... --load` (the Dockerfile's own locked
  install), optionally runs `python -c "import <smoke-module>"` in the image with no network (`smoke-module` input,
  validated as a dotted module name), and outputs `image-digest` and writes it to the job summary (tests).
- `build-only: "true"` skips, at step level, every push, attestation, release-evidence, artifact-upload and l9-deploy
  dispatch step and the analysis-artifact download; the build carries no `--push`, `--provenance` or `--sbom` (tests).
  A composite action has no jobs, so job-level skipping belongs to the caller.
- Read-only: build-only needs no secret; GHCR login runs only when a `github-token` is passed (`packages: read` for a
  private base image); the caller grants `contents: read` (and `packages: read` only if needed).
- `build-only: "false"` runs today's publishing build command argument for argument (test).

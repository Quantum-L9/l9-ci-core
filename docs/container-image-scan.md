# Container image vulnerability scan

`.github/actions/container-release` scans every image it builds before anything
is pushed, attested or dispatched (MC-A346, campaign CI-CONVERGENCE-2026-12-13,
lane I-imgscan). The scan runs in both modes: release and `build-only`.

## Order of steps

1. **Scan build:** the image is built from the same inputs as the publishing
   build and loaded locally (`--load`, tag `<image>:<sha>-scan`), so what fails
   the scan never reaches a registry. A release that already published its image
   pulls that one instead (see below). Either is saved as an archive, and its
   config digest is recorded.
2. **Database:** grype's v6 database listing is read from
   `https://grype.anchore.io/databases/v6/latest.json` (no authentication). The
   listing must be `active`, name a v6 archive, and have been built within 5 days.
   The archive is downloaded, and its sha256 must equal the listing's checksum.
3. **Scan:** grype at the version Core's toolchain lock selects (`grype` in
   `install-consumer-ci/toolchain-lock.json`) and the digest in
   `locks/grype-<version>.json` (AGENTS.md §74), read by
   `image_scan.py grype-image` from the same pinned Core revision, runs in a
   container with `--network none`. It imports the verified
   database and scans the saved archive. Database auto-update and update checks are off.
4. **Threshold:** `image_scan.py evaluate` counts findings by severity, writes
   the step summary, and fails at the configured threshold.
5. **Evidence:** the grype JSON and SARIF, the rendered ignore config, the
   verdict and the scanned config digest are uploaded as the artifact
   `l9-image-scan-<run id>-<attempt>-<job>` (output
   `vulnerability-scan-artifact`) for 90 days. This happens even when the
   threshold failed.
6. **Publishing build:** it reuses the Buildx cache from step 1 and pushes the
   image under `<image>:<sha>` and the release's own tag. A release that already
   published its image skips this build (see below).
7. **Same image:** the shipped image's config digest must equal the scanned
   one. In a release that is the linux/amd64 manifest of the pushed index
   (attestation manifests are skipped); in `build-only` it is the loaded image.
   A mismatch fails the job before attestation, release evidence or
   dispatch.

### A repeated release keeps its image

Two builds of one commit give two different digests, so running a release again
used to deploy a second image under the same version. The step "Find the image
this release already published" now looks first. It finds the image by the
release's own tag, `<image>:<sha>-<12 hex>`: a hash of the workflow, its ref, the
context, the Dockerfile path and the name of the revision build argument. So
neither another ref of the same commit nor another Dockerfile can stand in for
it. It keeps the image only when `gh attestation verify` proves that this same
workflow, at this ref and commit, attested it.

A kept image is pulled, scanned with today's vulnerability database and the
released commit's threshold and ignore file, and shipped as it is: no build, no
push, no second attestation. A fixable Critical found since the first release
therefore stops the repeat, and so does an ignore entry that has expired since.
A new version is the way out.

The image is built, as before, when nothing is published under that tag yet, and
when this release did not attest what is there, for example after a run that
stopped between its push and its attestation. Only a plain "no" is believed at once:
the registry does not find the tag, or the attestation is missing or another
release's. Anything else is asked three times, five seconds apart. When the registry
or GitHub still does not answer, or the answer is cut off or unreadable each time, the
release stops before it builds anything, because a lost answer proves neither; running
it again is safe. A refusal of the registry that names no outage, a 403 for example,
then counts as "not published", so that a first release cannot hang on its wording.
`build-only` never looks.

Not covered:

- Two runs of one release at the same moment build two images. Give the release
  workflow a `concurrency` group.
- A version whose tag pins an earlier Core revision is repeated with that revision's
  action and still builds again.
- A release job inside a reusable workflow is never recognised, because its
  attestation names the called workflow. It builds as before.
- A file that an earlier step of the run writes into the build context is not part
  of the tag. When its content changes, for example with a repository variable, a
  repeat still ships the first image.

SARIF is uploaded only as an artifact. Uploading it to code scanning would need
`security-events: write`, a permission the action does not request. A caller
that holds that permission may upload `grype.sarif` itself.

## Inputs

| Input | Default | Meaning |
|---|---|---|
| `vulnerability-fail-on` | `critical` | `critical` fails on any Critical finding that has a fix available. `none` opts out: it reports and never fails. Any other value fails the run. The default was `none` until AGENTS.md §75 (2026-12-16). |
| `vulnerability-ignore-file` | `.l9/image-scan-ignore.yaml` | Consumer-owned ignore file. Absent means no ignores. |

Findings with no fix available are counted but never gated: the consumer can do
nothing to clear them.

## Ignore file

```yaml
schema: l9.image-scan-ignore/v1
ignores:
  - id: CVE-2026-5450
    package: libc6
    reason: no fixed glibc in the Debian 12 base yet; tracked in <issue>
    expires: 2027-01-31
```

Every entry has exactly these four non-empty fields. The `id` is a CVE or GHSA
id, and `expires` is a date (`YYYY-MM-DD`, quoted or not; a timestamp is
rejected) no earlier than today and no more than 90 days ahead. When the file
exists, the action reads it with PyYAML at Core's pin (`requirements-ci.txt`)
in a virtual environment of its own. An expired, malformed, duplicate or over-long entry fails the scan
instead of being dropped: dropping it silently would turn an ignore into a
surprise block, and keeping it would make it a permanent waiver. Ignored
matches are counted in the summary.

## Local reproduction

```bash
python3 .github/actions/container-release/image_scan.py evaluate \
  --report grype.json --fail-on critical --image <ref> \
  --db-built <iso time> --verdict verdict.json
```

Tests: `tests/workflows/test_container_image_scan.py`.

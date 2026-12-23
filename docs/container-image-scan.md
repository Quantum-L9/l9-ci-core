# Container image vulnerability scan

`.github/actions/container-release` scans every image it builds before anything
is pushed, attested or dispatched (MC-A346, campaign CI-CONVERGENCE-2026-12-13,
lane I-imgscan). The scan runs in both modes: release and `build-only`.

## Order of steps

1. **Scan build:** the image is built from the same inputs as the publishing
   build and loaded locally (`--load`, tag `<image>:<sha>-scan`); it never
   reaches a registry. It is saved as an archive, and its config digest is
   recorded.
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
6. **Publishing build:** unchanged. It reuses the Buildx cache from step 1.
   A release that already published its image skips this build (see below).
7. **Same image:** the shipped image's config digest must equal the scanned
   one. In a release that is the linux/amd64 manifest of the pushed index
   (attestation manifests are skipped); in `build-only` it is the loaded image.
   A mismatch fails the job before attestation, release evidence or
   dispatch.

### A repeated release keeps its image

Two builds of one commit give two different digests, so running a release again
used to deploy a second image under the same version. The step "Find the image
this release already published" now looks up `<image>:<sha>` first. It keeps that
image only when `gh attestation verify` proves that this same workflow, at this
ref and commit, attested it. Each of the two questions is asked up to three
times, because a lost answer would otherwise read as "not published". A kept
image is pulled and scanned at today's threshold, then shipped as it is: no
build, no push, no second attestation. A Critical found since the first release
therefore still stops the repeat; a new version fixes it.

In every other case the image is built as before: a first release, an image a run
pushed but did not live to attest, and an image attested by another workflow or
ref. `build-only` never looks.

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

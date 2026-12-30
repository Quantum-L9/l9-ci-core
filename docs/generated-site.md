# Generated sites

Owner decision, 2026-12-30: "For website CI, adopt proportionate validation using existing Core
machinery. No artificial tests merely to satisfy a gate."

## The problem

A repository that holds only compiled website output has no test suite. Core's required check failed
it twice: the expense judge returned `ZERO_TESTS`, and repository verification, where a contract is
required, failed for an absent `.l9/repo-workflow.json`. The only ways to pass were an invented test
or a `repo-test` leaf that tests nothing.

The generator judges the site before it publishes: discoverability, headers, layout, accessibility
and performance. Core does not repeat that. In the site repository two things can still go wrong: a
file changes without the generator, or the published tree no longer installs, checks or builds.

## The class

The claim is the generator's own `.l9/generated-manifest.json`, schema
`website-bot.generated-manifest/v1`, in a repository with no `.l9/repo-workflow.json`. A repository
that declares a contract is held to its contract.

`tools/generated_site.py` proves the claim on the committed tree. It reads git objects, runs nothing
of the repository, and refuses what it cannot read. All of this must hold:

| Evidence | Refused when |
|---|---|
| Published files | A manifest path is not a committed regular file, or the digest over them is not `sourceDigest` |
| Nothing added to the build | A file the manifest does not list is under `src/`, `public/`, `api/`, `node_modules/` or `.vercel/`, or is root build configuration (`vercel.*`, `middleware.*`, a lockfile, `.npmrc`, `.env*` and the like) |
| Only generated code | Web code lies outside the root, `src/` and `public/`, is not listed, or lacks the generator's `L9_META: layer=generated_site` line; or any other code exists, such as Python, a shell script or a Makefile |
| A site, not a package | `package.json` is not private, publishes code or a workspace, does not depend on `astro`, or its `check` and `build` are not `astro check` and `astro build` |

These stay allowed: documentation under `docs/`, `README.md`, `.gitignore`, `.github/`,
`.env.example`, and ownership proofs in `public/` (`google<16 hex>.html`, a key file of 8 to 128
letters, digits or dashes ending in `.txt`, and `.well-known/` one level deep).

A manifest is a file its own repository writes, so a correct one proves nothing alone. A library, a
service or an application that writes itself a perfect manifest is still refused on the other rows.

**A site with tests is not in the class.** One test file, runner configuration, runner dependency or
test script is enough. Core then judges the repository as any other, and names what it found.

### The digest

One record per manifest path whose first segment is not `.l9`: the path, NUL, the sha256 of the bytes
in lowercase hex, NUL, the size in decimal, LF. Records are ordered by the path's UTF-16 code units
(JavaScript's `<`) and hashed together. `sourceDigest` is that sha256 in hex, with no prefix.

## What runs

| Phase | What |
|---|---|
| `integrity` | The evidence above, with no install |
| `setup` | `npm ci --ignore-scripts` |
| `check` | `npm run check` (`astro check`) |
| `build` | `npm run build` (`astro build`) |

The scanners are jobs of their own and run as in every repository. Node.js is the runner image's.
There is no new check, no action input and no consumer setting.

## What is recorded

- The judge's verdict is `GENERATED_SITE`. It replaces `ZERO_TESTS` and nothing else: a finding
  against one of the repository's workflows keeps its verdict. A refused claim is
  `GENERATED_SITE_REFUSED`, with each reason.
- Repository verification's `status` is `generated_site`, never `pass`. A refused claim is `fail`
  with failure kind `contract`; a failed command is `fail` with kind `command`.
- The receipt's `selected_suite.action` is `generated_site`, its `reason` lists the validations that
  ran, and `phases` holds the four phases. `verdict.result` is `incomplete`, never `pass`, and
  `tests_passed` is `unknown`: no test ran and none is claimed. Both receipt validators refuse one
  that says otherwise. Such a run is not reused (`docs/receipt-reuse.md`).

## The qualification receipt (optional)

`.l9/site-qualification.json`, schema `l9.site-qualification/v1`
(`.l9/site-qualification.schema.json`), lets the generator say which `dist/` it qualified. Every field
is required and no other is admitted:

| Field | Value |
|---|---|
| `schema` | `l9.site-qualification/v1` |
| `source_digest` | The manifest's `sourceDigest`, 64 hex |
| `dist_digest` | `sha256:` and the digest above over every file in `dist/`, paths relative to `dist/`, nothing excluded |
| `artifact_manifest_sha256` | 64 hex |
| `compiler_version` | 1 to 64 of letters, digits, `.`, `_`, `+`, `-` |
| `authority_revision` | 40 hex |
| `node_version` | `x.y.z` |

Core compares `dist_digest` with the `dist/` it built. The result is in the receipt's `reason`: equal,
different, not compared and why, or `qualification receipt absent`. It never blocks. A hosted
runner rebuilt `dist/` byte for byte on two generated sites, one run each (2026-12-30).

## Consequences

- A dependency update opened by a bot changes `package.json` or the lockfile, so it is refused.
  Update the dependency in the generator and publish again.
- A change that deletes the contract its base declared fails, even with a manifest beside it.
- A hand-written site or application is not in the class. It declares an ordinary execution contract
  (`docs/repository-execution-runtime.md`).
- Check a local checkout with `python3 -I tools/generated_site.py <checkout>`.

## Limits

- The evidence shows that the tree is what the manifest describes and that it has the shape of a
  generated Astro site. It does not prove who wrote the manifest: the generator does not sign it.
- `.l9/` files are outside the digest, so `.l9/build-sandbox.json` is not verified.

Tests: `tests/tools/test_generated_site.py`.

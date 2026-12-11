# CIA-BIND-FOLLOW-DEPLOYED — bindings follow the deployed version (Core engine)

Campaign `ci-autonomy-12-11`, lane `CIA-BIND-FOLLOW-DEPLOYED` (part 1: Core engine), assignment `M-ASN-CI-29`.

## SPEC

- bindings.yaml accepts an optional version source of a deployed-readiness kind (url, field); absent = unchanged behaviour (test).
- With it, the target version is the readiness field's value resolved to the exact published release; a fake readiness of 3.4.7 with releases 3.4.7 and 3.4.8 targets 3.4.7 (test).
- Readiness error, missing/invalid field, or no matching published release yields a blocked verdict with a reason and no PR (three tests).
- After resolution the existing refresh + coupled lock + manifest-field path runs unchanged (test using a fixture consumer with a JSON manifest field and uv.lock).
- The deployed binding class is untouched and refuses the new field (test); schema and docs updated; Core's documented gate passes.

CTO directive (refines the brief per master `M-ANS-CI-33`): define the `l9.deployed.v1` repository_dispatch contract (client_payload `source_kind`, `repository`, `version`, `tag`, `image_digest`, `environment`) as a JSON Schema beside Core's other `l9.*` contracts, and an engine entry point that converges exactly the bindings whose deployed-readiness source points at that repository, validating the payload version against the readiness endpoint and failing closed on mismatch; the scheduled poll stays the fallback using the same resolver.

## Decisions

| Decision | Choice | Why |
|---|---|---|
| Key name | `version_source: {kind: deployed-readiness, url, field, environment?}` | `deployed` is already a class meaning the opposite (dispatch). |
| Release lookup | tag `v<version>` in the binding's channel, peeled via the same `ls-remote` listing as `channel_head` | One resolver for the tag/commit identity; `fetch_identity` then reads the release document unchanged. A version outside the channel is "no release". |
| Readiness transport | HTTPS only (also after redirects), 10 s timeout, 1 MiB cap, no auth header | A GitHub token must never reach a non-GitHub host; bounded inputs. |
| Optional `environment` | Narrows event selection only | A staging deploy event must not select a binding that follows production readiness. |
| Event schema location | `.l9/deployed-event.schema.json` | Core's `l9.*` contracts live in `.l9/*.schema.json` (no `schemas/` directory exists). |
| Event entry point | `plan|converge --event` reading the event on stdin (1 MiB cap), `converge(..., event=)` | Same resolver as the scheduled path; the webhook form (`action`) is accepted so `< "$GITHUB_EVENT_PATH"` passes unchanged. Stdin rather than a path argument: the CLI never opens a file it was handed (SonarCloud pythonsecurity:S8707 on the first head). |
| Docs | `docs/CONVERGENCE.md` (the bindings doc `binding-converge.yml` already cites, absent until now); no `AGENTS.md` section | The brief asks for the bindings doc or the AGENTS.md section; an AGENTS.md tail append textually conflicts with open PR #551's append (publish overlap gate), and the doc is the single place bindings are documented. |
| Tests | appended to `tests/bindings/test_converge_git.py` | Reuses its real-git fixtures and is already in the self-CI census. |

Out of lane: the Cursor-Governance consumer declaration, the template trigger on Memory deploy, the l9-deploy sender, l9-graphiti-memory, l9-repo-template.

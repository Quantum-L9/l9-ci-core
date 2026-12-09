# INT-CORE-RESOLVER — lane spec (FACTORY-RELIABILITY-01)

Objective: activate the current privacy-safe Resolver workflow pin in the Core listener merged as
l9-ci-core #477 (`.github/workflows/core-nightly-feedback.yml`, merge `9e16f272`), and record live run proof
that the activated Resolver workflow runs and publishes correctly.

Out of scope (PR-queue lane): Core #451 #466 #467 #473 #484 #489 #490 #492 #494 #495 #496.

## Requirements

1. Core's listener pins the privacy-safe Resolver workflow revision on Resolver `main`.
2. A live Resolver workflow run on the activated pin completes successfully; its run URL is recorded below.
3. No raw logs, source content, secrets or developer identities appear in the run's published output.
4. Required checks are green on every lane PR before merge.

## The pin

| | Before (#477) | After (this lane) |
|---|---|---|
| `resolver-feedback.yml@` | `989def385b1a49e450163bec87627a2c962ea705` (Resolver #97) | `af24165e6c89b822f80763751109040fe893bc20` (Resolver #101, `main` tip) |
| `RESOLVER_REF` inside it | `858d42f50f9eee8810a5b4a639501ea27fd3c1da` | `f09920887e5ecd4200d6f91fb86c3846cf57d2db` |

`af24165e` is a descendant of `989def38` and differs from it in `resolver-feedback.yml` only by
`RESOLVER_REF`; inputs (`run-id`, `attempt-number`) and the two required secrets (`L9_FEEDBACK_TOKEN`,
`L9_FEEDBACK_PSEUDONYM_KEY`) are unchanged. The new `RESOLVER_REF` carries Resolver #98 (`c41a6f35`,
RES-MECH-PSEUDONYM: `failure.mechanism` never undoes the repository pseudonym; drain-path privacy validation,
`tests/privacy/test_mechanism_privacy.py`) and #95 (`fdc29132`, RES-SUBJECT-UNBOUND), which `858d42f5` lacks.
That is why `989def38` is not the privacy-safe revision and `af24165e` is.

Lane paths:

- `.github/workflows/core-nightly-feedback.yml` (the `uses:` SHA only)
- `tests/workflows/test_phase_scope.py` (`RESOLVER_SHA` only)
- `docs/specs/CORE-FEEDBACK-TRIGGER-WRITE.md` (requirement 4 SHA and the secret-contract references)
- `docs/campaigns/ci-fr01/lanes/INT-CORE-RESOLVER.md` (this spec)

D19: the listener has no `workflow_call`; no consumer calls or pins it. No consumer-facing input, check,
facade, tag or pin changes.

## Live run proof

The listener fires only on a failed `schedule` / `workflow_dispatch` run of "Nightly findings sink (Core)".
The sink runs on schedule daily (`47 8 * * *`) and has failed on every scheduled run since 2026-12-01, so the
first scheduled run after this lane merges exercises the activated pin with no manual dispatch.

Run URL: PENDING — recorded by a follow-up commit on this lane once the run completes.

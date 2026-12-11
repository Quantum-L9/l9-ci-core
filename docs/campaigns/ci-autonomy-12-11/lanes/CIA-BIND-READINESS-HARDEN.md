# CIA-BIND-READINESS-HARDEN — harden the deployed-readiness read

Campaign `ci-autonomy-12-11`, lane `CIA-BIND-READINESS-HARDEN`, follow-up to `CIA-BIND-FOLLOW-DEPLOYED` (l9-ci-core#552, master audit comment 7636958203).

## SPEC

- tools/l9_bindings/readiness.py refuses a URL whose host resolves to a private, loopback, link-local or unspecified address, including after a redirect (tests for 127.0.0.1, 10.x, 169.254.x, ::1, and a redirect to one).
- A non-200 final status is a blocked verdict (test).
- One overall request deadline covers connect, redirects and body (test with a slow fake).
- Verdict and error text never echo the readiness field's value or the response body; name the field and the reason only (test).
- Downgrade-on-rollback stays intended per the operator ruling: no change, and one test pins it.

## Decisions

| Decision | Choice | Why |
|---|---|---|
| Address check | `check_host` resolves the host (`getaddrinfo`) and refuses if **any** answer is loopback, link-local, unspecified, private, multicast or reserved (IPv4-mapped IPv6 unwrapped); run for the first URL and in the redirect handler for every target | The spec's four classes plus multicast/reserved: strictly narrower, never wider. |
| Rebinding | `_PublicHTTPSConnection.connect` re-checks the socket's peer address after connect and closes on a forbidden one | A name can re-resolve between the check and the connect; the peer is the address actually used. Consequence: through an HTTPS proxy on a private address the read is refused (fail closed); hosted runners have none. |
| Final status | exactly 200, else `ReadinessError` → blocked | 3xx are followed by the handler, 4xx/5xx were already errors; 2xx other than 200 (201/204/206) are now refused too. |
| Overall deadline | `fetch(url, deadline=10)` runs the request on a daemon thread and waits at most `deadline` seconds for resolution, connect, redirects and the whole body | urllib's `timeout` bounds each socket operation, not the request; a trickling body or a redirect chain could otherwise exceed it without bound. |
| No echo | errors name the URL, the field and the reason (`reports no`, `is not a string`, `is not a MAJOR.MINOR.PATCH version`); `converge._target` says `holds no release for the version <url> reports in <field>` and `reports a different version` instead of quoting it | The endpoint's output is untrusted and must not reach a verdict, a log or a PR. The event's own version may still appear (it is the event's claim, validated by `event.parse`). |
| Rollback | unchanged: a deployed version below the pin is the target | Operator ruling 2026-12-11; pinned by `test_a_rollback_on_the_deployment_is_followed_down`. |

Tests: `tests/bindings/test_converge_git.py` (`ReadinessHardeningTests` and three `FollowDeployedConvergeTests` cases).

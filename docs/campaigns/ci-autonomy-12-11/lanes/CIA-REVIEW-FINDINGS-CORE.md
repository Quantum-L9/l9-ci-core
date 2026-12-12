# CIA-REVIEW-FINDINGS-CORE — non-blocking findings from the #553 audit

Campaign `ci-autonomy-12-11`, lane `CIA-REVIEW-FINDINGS-CORE`: the non-blocking findings of the master's audit of l9-ci-core#553 (merged).

## SPEC

In tools/l9_bindings/readiness.py:

- Also refuse the CGNAT range 100.64.0.0/10 and the NAT64 prefixes 64:ff9b::/96 and 64:ff9b:1::/48, with tests.
- Error and verdict text no longer echo the redirect Location value, with a test.
- Tests for fe80:: (link-local), fc00::/7 (unique-local) and IPv4/IPv6 multicast.
- Remove the stray unused `import socket`.
- No other behaviour change; downgrade-on-rollback stays pinned.

## Decisions

| Decision | Choice | Why |
|---|---|---|
| CGNAT / NAT64 | `_TRANSLATED_NETWORKS` checked before the `ipaddress` flags (after unwrapping IPv4-mapped IPv6) | Python flags neither range as private; both can front an internal address. Boundary tests show 100.63.255.254 and 100.128.0.1 stay public. |
| Location echo | `check_host(url, shown=...)`: for a redirect the text is `the redirect target of <original URL> …` with the reason only, never the target URL, its host or its resolved address; the off-HTTPS refusal no longer quotes the target | The target is the endpoint's `Location` header, i.e. its untrusted output. The first URL is the consumer's own declaration and is still named. |
| Stray import | The two `import socket` lines inside the `STALE` and `COUPLED_STALE` script fixtures in `tests/bindings/test_converge_git.py` | They were introduced by #553's import edit; the module-level `import socket` there and in `readiness.py` are used. |
| Rollback | unchanged; `test_a_rollback_on_the_deployment_is_followed_down` untouched | Operator ruling 2026-12-11. |

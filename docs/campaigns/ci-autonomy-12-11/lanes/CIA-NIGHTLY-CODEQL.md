# CIA-NIGHTLY-CODEQL — lane spec

Campaign `ci-autonomy-12-11`, lane `CIA-NIGHTLY-CODEQL`; answers M-ANS-CI-12 and M-ANS-CI-13 (option b).

## SPEC

- promotion_canary loader accepts optional boolean "canary" (default true); canary:false + nightly:false is refused.
- PR canary matrix excludes canary:false entries; nightly plan includes every nightly entry (tests for both).
- .l9/promotion-canary.json: 13 new canary:false entries with the private flags listed above; .github entry loses "nightly": false and keeps its canary leg.
- Planning the shipped file yields exactly 6 canary repositories and 19 nightly repositories (test).
- Docs describing the file's fields are updated; Core's documented local gate and the affected tests pass.

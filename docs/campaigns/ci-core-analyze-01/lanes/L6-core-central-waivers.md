# L6 — Core central waivers for CEG's remaining test-only findings (HELD)

**State: HELD (operator call; master 2026-12-01T16:31Z and 16:37Z).** It is
released only after L8 has merged and been picked up through a Core SDK pin
advance, and a real central run on CEG gives the remaining counts. The design
then returns to the operator.

## Design (not dispatched)

- Path: `.github/actions/resolve-governance/finding-waivers.yaml`
  (`l9.finding-waivers/v1`, currently `"waivers": []`).
- Expected size: 32 entries. These are 30 baseline-rule hits
  (`baseline.python.hardcoded-credential` ×20, `sql-string-format` ×7,
  `group-or-other-writable-file-mode` ×2, registry `insecure-hash-algorithm-sha1` ×1)
  plus the two peer-URL hits L8 does not cover. The exact list comes from the
  post-L8 run, never from the triage table.
- Each entry is bound to repository + exact path + native rule id, and carries
  owner, reason and an expiry ≤ 90 days. There are no globs and no
  repository-wide waivers.
- Tests first: the ledger validates, each waiver matches only its own path and
  rule, and an expired waiver stops matching.

## Why held

A waiver accepts an open finding, like D7(b). Whether to waive, fix or keep
these advisory is the operator's decision.

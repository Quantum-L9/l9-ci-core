# Nightly findings sink: the scan-key shadow (2026-12-22)

CI-SELECTIVE-REUSE-01 P2 L-G. The reuse law is docs/receipt-reuse.md.

Each night the sink rescans every repository, and about half have not changed since
an earlier night. `tools/sink_reuse.py` records what a rescan would have repeated. It
is a **shadow**: every scan still runs, and no sink step waits on it.

After its scans each leg uploads `l9-sink-scan-key.json` (`l9.sink-scan-key/v1`): the
revision, the runner image and, per scanner, a digest of the text of the steps that
ran it plus a digest and count of what it found in tracked files. It holds no
finding. When a sink run of the last 7 days on Core's default branch has an equal
key, the leg prints whether both scans found the same: `agrees` or `MISMATCH`.

| Scanner | Its inputs | When a rescan would repeat |
|---|---|---|
| CodeQL | version, checksum, suite and options in the steps | revision and runner image unchanged |
| bandit | its version and options in the steps | the same |
| Biome, Semgrep | the same, plus actions pinned to a Core revision | also only while Core's pin stands, which moves most days |
| pip-audit, npm audit, gitleaks | an advisory database, or the secret scan | never: they stay live (AGENTS.md §81) |

A skipped scan would not clear a finding. A CodeQL category with no upload keeps its
open alerts, the ratchet judges it by them, and a category is retired only on
positive evidence of removal (`retired`).

Tests: `tests/tools/test_nightly_sink.py` (`SinkReuseShadowTests`).

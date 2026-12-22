# Nightly findings sink: the scan-key shadow (2026-12-22)

CI-SELECTIVE-REUSE-01 P2 L-G. The reuse law is docs/receipt-reuse.md.

Each night the sink rescans every repository, and about half have not changed since
an earlier night. `tools/sink_reuse.py` records what a rescan would have repeated. It
is a **shadow**: every scan still runs, and no sink step waits on it.

After its scans each leg uploads `l9-sink-scan-key.json` (`l9.sink-scan-key/v1`): the
revision, the runner image and, per scanner, a digest of the text of the steps that
decide what it reports plus a digest and count of what it found in tracked files. It
holds no finding. When a sink run of the last 7 days on Core's default branch has an
equal key, the leg prints whether both scans found the same: `agrees` or `MISMATCH`.

**The steps.** A scanner's digest covers the sink job's own settings and every step
that decides what the scanner reports: the checkout, its Python, its scan and its
SARIF projection. `SCANNERS` in the tool lists them, and `OTHER_STEPS` lists the
steps that decide nothing for these scanners. A sink step in neither list is an
error: `tests/tools/test_nightly_sink.py` fails until someone places it.

**The comparison.** The artifact name holds the scanned revision, so one listing
finds every key of that revision among the week's runs, at any attempt. Without an
equal key the line says how many keys and runs it checked, and names what it could
not read (`NOT READ`). When the history cannot be read, the log says the key was
recorded and not compared, and the key says so in `shadow` (`compared: false` and the
reason).

| Scanner | Its inputs | When a rescan would repeat |
|---|---|---|
| CodeQL | version, checksum, suite, options and Python in the steps | revision and runner image unchanged |
| bandit | its version, options and Python in the steps, with what pip-audit installs into that Python | the same |
| Biome, Semgrep | the same, plus actions pinned to a Core revision | also only while Core's pin stands, which moves most days |
| pip-audit, npm audit, gitleaks | an advisory database, or the secret scan | never: they stay live (AGENTS.md §81) |

A skipped scan would not clear a finding. A CodeQL category with no upload keeps its
open alerts, the ratchet judges it by them, and a category is retired only on
positive evidence of removal (`retired`).

Tests: `tests/tools/test_nightly_sink.py` (`SinkReuseShadowTests`).

# Core keeps the CEG and EIE pins current

Goal: Core's binding engine keeps moving the Core pins that
Quantum-L9/Cognitive.Engine.Graphs#881 and
Quantum-L9/Enrichment.Inference.Engine#639 added, so they never go stale.

- `.l9/release-plane.yaml` declares each of the seven workflow files with only
  the Core surfaces that file really uses at its merged main:
  - CEG `accept-eie-ceg.yml`, `accept-gate-seam.yml`, `ci-quality.yml`,
    `nightly.yml`;
  - EIE `accept-eie-ceg.yml`, `accept-gate-seam.yml`, `l9-contract-control.yml`.

  Follow the existing CEG `sonar.yml` and EIE `ci.yml` entries.
- `tools/check_release_writers.py` passes, and a test shows the engine's
  core-ref scan finds these pins and would propose moving them. That test fails
  without the new entries.
- No existing entry, safeguard or test is weakened.

Out of scope: the `v2` tag, any release or tag, workflows, `tools/`, and every
other repository.

# L11 — render-publication accepts gate-result 1.0.0 and 1.1.0 (F11)

**State: released by the master (2026-12-01T19:32Z).** Tests first, written by
the auditor; the builder implements; the auditor audits the exact head. The
lane is independent of L9.

## Problem (F11)

`.github/actions/render-publication/render.py:23` pins
`GATE_SCHEMA_VERSION = "1.0.0"`, and `validate_gate_result` (`:68-71`)
raises `gate result has unsupported schema version` for anything else.
l9-ci-sdk #147, which is in `7de738e9`, emits `l9.gate-result/v1`
`schema_version` `1.1.0`, where the reasons name their subjects.

`render-publication` is used only through `publish-analysis.yml`, which only
`self-analysis.yml:52` calls. That path runs on Core's own self SDK pin
`bc678190`, so no consumer is affected today. The next Core self-SDK advance
past #147 would break Core's own publish-check.

The other reader, `container-release/release.py:156-158`, checks protocol and
status only. It is out of scope.

## Objective

1. `render.py` accepts exactly the schema versions in an explicit allowlist,
   `{"1.0.0", "1.1.0"}`. Any other value, a missing value or a non-string still
   raises the same `PublicationError`.
2. For 1.1.0 every existing field check stays. The builder states, from the
   SDK's published gate-result schema at `7de738e9`, which fields 1.1.0 adds
   or changes, and whether the rendered output needs them. Rendering for 1.0.0
   is byte-identical to today.

## Exclusive write paths

- `.github/actions/render-publication/render.py`
- `tests/actions/`: the render-publication tests and new test files there.

## Tests first (auditor)

- A real redacted 1.1.0 gate-result is accepted and renders. Take it from an
  SDK fixture or schema example at `7de738e9`; never fabricate one.
- 1.0.0 renders byte-identically to main.
- `1.2.0`, `2.0.0`, `""`, a missing version and `1` (an int) are each refused
  with the existing error.
- The existing render-publication tests stay green and unweakened.

## Delivery

The change reaches Core's own self-analysis at its next pin. No consumer is
affected and no pin advance is needed for this lane.

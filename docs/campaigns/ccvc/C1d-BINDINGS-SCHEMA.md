# CCVC C1d: `.l9/bindings.schema.json` agrees with the engine loader

Lane: CCVC-C1d-BINDINGS-SCHEMA (CTO ASSIGN, 2026-12-10; defect found by B25).
Coding-agent mode is ACTIVE: projection `l9.projection/coding-agent-execution@1`,
bundle @acbd296b0714.

## Defect 1: the digest conditional fired without `fields`

The binding's last `allOf` entry was:

```json
{ "if": { "properties": { "fields": { "required": ["digest"] } } },
  "then": { "required": ["artifact"] } }
```

When an instance has no `fields`, `properties` is vacuously satisfied, so the
`if` holds and `artifact` becomes required. Every library binding has no
`fields`, so every library binding failed.

Witnesses: the real `.l9/bindings.yaml` of Constellation.Gate, CEG and EIE,
validated with jsonschema 4.26.0 against the schema at `5ca5197`. Each gives:

```text
Cognitive.Engine.Graphs.bindings.yaml ["'artifact' is a required property"]
Constellation.Gate.bindings.yaml ["'artifact' is a required property"]
Enrichment.Inference.Engine.bindings.yaml ["'artifact' is a required property"]
```

`tools/l9_bindings/model.py` `parse` accepts all three. Its rule is
`if "digest" in binding.fields and not binding.artifact`, which fires only when
a digest field is declared.

**Fix.** The `if` now also requires `fields`:
`{"required": ["fields"], "properties": {"fields": {"required": ["digest"]}}}`.
A declared `fields.digest` still requires `artifact`, in both the schema and the
loader (`test_a_digest_field_still_requires_an_artifact_in_both`).

## Defect 2: the schema refused a list of destination paths

A field destination in the schema was one dotted path, or `{path: <one dotted
path>}`. The loader's `_paths` deliberately accepts more: "a dotted path or a
non-empty list of them". Every listed path is written.

The real consumer that uses the list form is Cursor-Governance. Its `memory`
contract binding declares `fields.version` as
`[expected_package_version, release_evidence.package_version]`. Core's own
`CONTRACT` example in `tests/bindings/test_units.py` uses the same form.
Under the old schema that document fails with:

```text
['expected_package_version', 'release_evidence.package_version'] is not valid under any of the given schemas
```

The new regression test found this defect when it checked the engine's own
examples against the schema.

**Fix.** A new `$defs/dotted_paths` accepts one dotted path, or a non-empty list
of them. Both the bare destination and the object's `path` use it, which is
exactly what `_paths` accepts.

- Each path keeps the same pattern. It equals the loader's `_DOTTED`,
  `^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$`.
- An empty list or a non-dotted entry is refused by both the schema and the
  loader (`test_a_field_takes_one_path_or_a_non_empty_list_in_both`).

**Direction.** The schema changed and the loader did not. The loader's
list-of-paths form is deliberate, documented in its error message, and relied
on by a live consumer.

## What did not change

No other constraint was relaxed. These are all as before:

- the closed objects (`additionalProperties: false`);
- the class conditionals:
  - library requires `lock`, `package` and `refresh`;
  - contract requires `file`, `fields` and `proof`;
  - deployed requires `environment`;
- `fields` requiring `version` and `revision`;
- the patterns, the `template` object shape, and `policy`.

The loader is untouched.

## Regression test (required check)

`tests/bindings/test_units.py` `SchemaTests` runs in the frozen census of
self-CI's required `Unit tests` job. That job installs
`requirements-repo-runtime.txt`, which pins `jsonschema==4.26.0`. The tests:

- `test_real_consumer_bindings_pass_the_schema_and_the_loader`: the four real
  consumer files in `tests/fixtures/consumer-bindings/` (sources and commit
  shas in its README) validate against the schema, with Core's own
  `check_schema` first, and parse with the loader.
- `test_the_engine_examples_pass_the_schema`: the suite's `CONTRACT` and
  `LIBRARY` examples pass both.
- `test_a_digest_field_still_requires_an_artifact_in_both`.
- `test_fields_without_a_digest_need_no_artifact_in_both`.
- `test_a_field_takes_one_path_or_a_non_empty_list_in_both`.

Against the old schema, the three library fixtures fail exactly as quoted
above. After the fix:

```text
tests/bindings/test_units.py::SchemaTests  5 passed, 12 subtests passed
tests/bindings + tests/workflows/test_phase_scope.py + test_self_ci_gating.py: 137 passed, 89 subtests passed
```

## Fixture sources

| Fixture | Source |
|---|---|
| `Constellation.Gate.bindings.yaml` | `Quantum-L9/Constellation.Gate@1b599afb19e82d973463f85f999cd690e258bc79` |
| `Cognitive.Engine.Graphs.bindings.yaml` | `Quantum-L9/Cognitive.Engine.Graphs@c01fd5573ac584024d5e62437c9bcf6d69fe7eea` |
| `Enrichment.Inference.Engine.bindings.yaml` | `Quantum-L9/Enrichment.Inference.Engine@54654027f9da525fa36ea79208b9e1ba9d48135a` |
| `Cursor-Governance.bindings.yaml` | `Quantum-L9/Cursor-Governance@88d6a0fb96f60cb1294e4ac81ce3342835177371` |

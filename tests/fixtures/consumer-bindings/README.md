# Consumer bindings fixtures

These are byte-for-byte copies of real consumers' `.l9/bindings.yaml` files,
taken at the commits listed below. They are regression data for
`.l9/bindings.schema.json` (CCVC C1d).

| Fixture | Source |
|---|---|
| `Constellation.Gate.bindings.yaml` | `Quantum-L9/Constellation.Gate@1b599afb19e82d973463f85f999cd690e258bc79:.l9/bindings.yaml` |
| `Cognitive.Engine.Graphs.bindings.yaml` | `Quantum-L9/Cognitive.Engine.Graphs@c01fd5573ac584024d5e62437c9bcf6d69fe7eea:.l9/bindings.yaml` |
| `Enrichment.Inference.Engine.bindings.yaml` | `Quantum-L9/Enrichment.Inference.Engine@54654027f9da525fa36ea79208b9e1ba9d48135a:.l9/bindings.yaml` |
| `Cursor-Governance.bindings.yaml` | `Quantum-L9/Cursor-Governance@88d6a0fb96f60cb1294e4ac81ce3342835177371:.l9/bindings.yaml` |
| `Cursor-Governance.coupled-memory.bindings.yaml` | `Quantum-L9/Cursor-Governance@6067eef5147649605b66a5136b0318c84c37e1d2:.l9/bindings.yaml` (the `memory` contract coupled to `uv.lock`, regression data for the default edge rule in `tools/l9_bindings/defaults.py`) |

The Gate, CEG and EIE files declare `library` bindings with no `fields`. The schema used to
require `artifact` for them even though the engine loader
(`tools/l9_bindings/model.py`) accepted them. The cause was that the digest
conditional also fired when `fields` was absent.

The Cursor-Governance file declares a `contract` binding. Its `fields.version` is a list of
dotted paths, which the loader's `_paths` accepts but the schema's `destination` did not.

`tests/bindings/test_units.py` `SchemaTests` checks that each fixture both
validates against the schema and parses with the loader.

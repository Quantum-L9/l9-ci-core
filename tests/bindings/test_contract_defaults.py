"""Contract defaults: the semantic compiler pin (MC-A431).

``.l9/binding-defaults.yaml`` ``contracts`` derives a contract binding where a
consumer carries the producer's JSON pin file. The worked case is Website-Bot's
``config/semantic-compiler.json`` (fixture: Website-Bot main 87b9446b, blob
116c480e), pinning Quantum-L9/l9-semantic-compiler-engine by ``sha``,
``version`` and ``package_digest`` (``sha256:<hex>`` over the package source
tree). What these tests hold:

* the default is derived only where the pin file exists, never for the producer
  itself, never auto-merged, and always proof-gated by the consumer's verifier;
* the target comes from the compiler's qualified release identity
  (``l9-release.json``, fixture: release v0.22.1);
* ``package_digest`` is taken only from a digest the release publishes under the
  named artifact, framed by the ``sha256:{digest}`` template. While the release
  publishes none (v0.22.1 today), the binding fails closed;
* a digest template may name ``{digest}`` alone.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import apply as writer  # noqa: E402
from l9_bindings import defaults, model  # noqa: E402

PINS = ROOT / "tests" / "fixtures" / "consumer-pins"
WEBSITE_PIN = PINS / "website-bot.semantic-compiler.json"
RELEASE = PINS / "sce-v0.22.1.l9-release.json"
WEBSITE_BOT = "Quantum-L9/Website-Bot"
COMPILER = "Quantum-L9/l9-semantic-compiler-engine"
PIN_FILE = "config/semantic-compiler.json"
TREE_DIGEST = "ab" * 32


def workspace(files: dict[str, pathlib.Path]) -> pathlib.Path:
    root = pathlib.Path(tempfile.mkdtemp(prefix="l9-contract-defaults-"))
    for name, source in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    return root


def compiler_binding(work: pathlib.Path) -> model.Binding:
    bindings = defaults.resolve(WEBSITE_BOT, work)
    assert bindings is not None
    (binding,) = bindings.bindings
    return binding


class DerivationTests(unittest.TestCase):
    def test_the_pin_file_derives_one_proof_gated_contract(self) -> None:
        binding = compiler_binding(workspace({PIN_FILE: WEBSITE_PIN}))
        self.assertEqual("semantic-compiler", binding.id)
        self.assertEqual("contract", binding.klass)
        self.assertEqual(COMPILER, binding.producer)
        self.assertEqual("v0", binding.channel)
        self.assertEqual(PIN_FILE, binding.file)
        self.assertEqual("scripts/c11/verify-semantic-compiler.ts", binding.proof)
        self.assertIs(False, binding.policy.auto_merge)
        self.assertIs(True, binding.policy.requires_proof)
        self.assertEqual(("version",), binding.fields["version"].paths)
        self.assertEqual(("sha",), binding.fields["revision"].paths)
        self.assertEqual(("package_digest",), binding.fields["digest"].paths)
        self.assertEqual("sha256:{digest}", binding.fields["digest"].template)

    def test_no_pin_file_derives_nothing(self) -> None:
        self.assertIsNone(defaults.resolve(WEBSITE_BOT, workspace({})))

    def test_the_producer_never_binds_to_itself(self) -> None:
        work = workspace({PIN_FILE: WEBSITE_PIN})
        self.assertIsNone(defaults.resolve(COMPILER, work))

    def test_a_declared_binding_for_the_same_file_replaces_the_default(self) -> None:
        work = workspace({PIN_FILE: WEBSITE_PIN})
        declared = {
            "schema": model.SCHEMA,
            "consumer": WEBSITE_BOT,
            "bindings": [
                {
                    "id": "compiler",
                    "producer": COMPILER,
                    "channel": "v0",
                    "class": "contract",
                    "file": PIN_FILE,
                    "fields": {"version": "version", "revision": "sha"},
                    "proof": "scripts/c11/verify-semantic-compiler.ts",
                }
            ],
        }
        (work / ".l9").mkdir()
        (work / ".l9" / "bindings.yaml").write_text(
            yaml.safe_dump(declared), encoding="utf-8"
        )
        bindings = defaults.resolve(WEBSITE_BOT, work)
        assert bindings is not None
        self.assertEqual(["compiler"], [b.id for b in bindings.bindings])

    def test_a_malformed_contract_default_fails_closed(self) -> None:
        good = yaml.safe_load(defaults.POLICY.read_text(encoding="utf-8"))
        contract = good["contracts"][0]
        cases = {
            "no proof": {k: v for k, v in contract.items() if k != "proof"},
            "unknown key": {**contract, "auto_merge": True},
            "digest template with another token": {
                **contract,
                "fields": {
                    **contract["fields"],
                    "digest": {"path": "package_digest", "template": "{version}"},
                },
            },
            "digest without artifact": {
                k: v for k, v in contract.items() if k != "artifact"
            },
        }
        for name, entry in cases.items():
            with self.subTest(name):
                path = pathlib.Path(tempfile.mkdtemp()) / "p.yaml"
                path.write_text(
                    yaml.safe_dump({**good, "contracts": [entry]}), encoding="utf-8"
                )
                with self.assertRaises(defaults.DefaultsInvalid):
                    defaults.load_policy(path)


class DigestTests(unittest.TestCase):
    def files(self) -> dict[str, str]:
        identity = json.loads(RELEASE.read_text(encoding="utf-8"))
        self.assertEqual("l9.release-identity/v1", identity["schema"])
        self.assertEqual("v0", identity["channel"])
        return dict(identity["files"])

    def test_today_the_release_publishes_no_tree_digest_so_it_fails_closed(
        self,
    ) -> None:
        binding = compiler_binding(workspace({PIN_FILE: WEBSITE_PIN}))
        files = self.files()
        with self.assertRaisesRegex(writer.ApplyError, "matches 0 published file"):
            writer.digest_for(binding, files)

    def test_a_published_tree_digest_is_written_as_sha256_prefixed(self) -> None:
        work = workspace({PIN_FILE: WEBSITE_PIN})
        binding = compiler_binding(work)
        files = {
            **self.files(),
            "l9_semantic_compiler-0.22.1.package-tree": TREE_DIGEST,
        }
        values = {
            "version": "0.22.1",
            "revision": "2b50c3192256eceb3f5a3a8b67383f38a268e6c2",
            "digest": writer.digest_for(binding, files),
        }
        _, after = writer.rewrite(work, binding, values)
        self.assertEqual(f"sha256:{TREE_DIGEST}", after["digest"])
        written = json.loads((work / PIN_FILE).read_text(encoding="utf-8"))
        self.assertEqual("0.22.1", written["version"])
        self.assertEqual(values["revision"], written["sha"])
        self.assertEqual(f"sha256:{TREE_DIGEST}", written["package_digest"])
        # Every other key, including the digest basis, is untouched.
        before = json.loads(WEBSITE_PIN.read_text(encoding="utf-8"))
        for key in set(before) - {"version", "sha", "package_digest"}:
            self.assertEqual(before[key], written[key])


class TemplateModelTests(unittest.TestCase):
    def binding(self, fields: dict) -> dict:
        return {
            "schema": model.SCHEMA,
            "consumer": WEBSITE_BOT,
            "bindings": [
                {
                    "id": "c",
                    "producer": COMPILER,
                    "channel": "v0",
                    "class": "contract",
                    "file": PIN_FILE,
                    "fields": fields,
                    "artifact": "*.package-tree",
                    "proof": "p",
                }
            ],
        }

    def test_digest_template_names_digest_only(self) -> None:
        base = {"version": "version", "revision": "sha"}
        model.parse(
            self.binding(
                {**base, "digest": {"path": "d", "template": "sha256:{digest}"}}
            )
        )
        for template in ("sha256:{version}", "{digest}-{tag}", "no token"):
            with (
                self.subTest(template),
                self.assertRaises(model.BindingsInvalid),
            ):
                model.parse(
                    self.binding(
                        {**base, "digest": {"path": "d", "template": template}}
                    )
                )

    def test_only_revision_note_and_digest_take_a_template(self) -> None:
        with self.assertRaises(model.BindingsInvalid):
            model.parse(
                self.binding(
                    {
                        "version": {"path": "v", "template": "{version}"},
                        "revision": "sha",
                    }
                )
            )


if __name__ == "__main__":
    unittest.main()

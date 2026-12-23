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
* ``package_digest`` is taken only from the release's own attestation: the
  top-level ``l9-release.json`` field ``package_digest`` (``sha256:<hex>``,
  MC-A434), framed by the ``sha256:{digest}`` template. A release without it
  (v0.22.1 today) blocks and proposes nothing; a release with it moves ``sha``,
  ``version`` and ``package_digest`` together in one PR, never auto-merged;
* a digest template may name ``{digest}`` alone.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import apply as writer  # noqa: E402
from l9_bindings import converge, defaults, model, remote  # noqa: E402

PINS = ROOT / "tests" / "fixtures" / "consumer-pins"
WEBSITE_PIN = PINS / "website-bot.semantic-compiler.json"
RELEASE = PINS / "sce-v0.22.1.l9-release.json"
WEBSITE_BOT = "Quantum-L9/Website-Bot"
COMPILER = "Quantum-L9/l9-semantic-compiler-engine"
PIN_FILE = "config/semantic-compiler.json"
TREE_DIGEST = "ab" * 32
COMMIT = "2b50c3192256eceb3f5a3a8b67383f38a268e6c2"
HEAD = remote.ChannelHead("v0", "v0.22.1", "0.22.1", COMMIT, COMMIT)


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


def release_document(*, package_digest: str | None) -> dict:
    """The v0.22.1 identity document, with or without the MC-A434 field."""
    document = json.loads(RELEASE.read_text(encoding="utf-8"))
    if package_digest is not None:
        document["package_digest"] = package_digest
    return document


def identity_from(document: dict) -> remote.ReleaseIdentity:
    """``fetch_identity`` over a release whose only document is ``document``."""
    release = {"html_url": "https://github.com/x/releases/v0.22.1"}

    def asset(_release: dict, name: str, _token: object) -> bytes | None:
        if name == "l9-release.json":
            return json.dumps(document).encode("utf-8")
        return None

    with (
        mock.patch.object(remote, "_release", return_value=release),
        mock.patch.object(remote, "_asset", side_effect=asset),
    ):
        return remote.fetch_identity(COMPILER, HEAD)


class AttestationTests(unittest.TestCase):
    """``l9-release.json`` top-level ``sha256:<hex>`` fields are attestations."""

    def test_package_digest_is_read_as_bare_hex(self) -> None:
        identity = identity_from(
            release_document(package_digest=f"sha256:{TREE_DIGEST}")
        )
        self.assertEqual({"package_digest": TREE_DIGEST}, identity.attestations)
        self.assertEqual(2, len(identity.files))

    def test_a_release_without_it_attests_nothing(self) -> None:
        identity = identity_from(release_document(package_digest=None))
        self.assertEqual({}, identity.attestations)

    def test_a_malformed_value_is_not_an_attestation(self) -> None:
        for value in (TREE_DIGEST, "sha256:" + "AB" * 32, "sha256:abc", "md5:x"):
            with self.subTest(value):
                identity = identity_from(release_document(package_digest=value))
                self.assertEqual({}, identity.attestations)


class DigestTests(unittest.TestCase):
    def test_a_release_without_package_digest_fails_closed(self) -> None:
        binding = compiler_binding(workspace({PIN_FILE: WEBSITE_PIN}))
        identity = identity_from(release_document(package_digest=None))
        with self.assertRaisesRegex(writer.ApplyError, "matches 0 published file"):
            writer.digest_for(binding, identity.files, identity.attestations)

    def test_the_attested_digest_is_written_as_sha256_prefixed(self) -> None:
        work = workspace({PIN_FILE: WEBSITE_PIN})
        binding = compiler_binding(work)
        identity = identity_from(
            release_document(package_digest=f"sha256:{TREE_DIGEST}")
        )
        values = {
            "version": "0.22.1",
            "revision": COMMIT,
            "digest": writer.digest_for(binding, identity.files, identity.attestations),
        }
        _, after = writer.rewrite(work, binding, values)
        self.assertEqual(f"sha256:{TREE_DIGEST}", after["digest"])
        written = json.loads((work / PIN_FILE).read_text(encoding="utf-8"))
        self.assertEqual("0.22.1", written["version"])
        self.assertEqual(COMMIT, written["sha"])
        self.assertEqual(f"sha256:{TREE_DIGEST}", written["package_digest"])
        # Every other key, including the digest basis, is untouched.
        before = json.loads(WEBSITE_PIN.read_text(encoding="utf-8"))
        for key in set(before) - {"version", "sha", "package_digest"}:
            self.assertEqual(before[key], written[key])

    def test_a_name_both_published_and_attested_is_refused(self) -> None:
        binding = compiler_binding(workspace({PIN_FILE: WEBSITE_PIN}))
        with self.assertRaisesRegex(writer.ApplyError, "ambiguous"):
            writer.digest_for(
                binding,
                {"package_digest": "cd" * 32},
                {"package_digest": TREE_DIGEST},
            )


def git(cwd: pathlib.Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


class ConvergeTests(unittest.TestCase):
    """Website-Bot at 0.19.0 against compiler release v0.22.1, end to end."""

    BRANCH = "l9/binding/semantic-compiler/0.22.1"

    def setUp(self) -> None:
        base = pathlib.Path(tempfile.mkdtemp(prefix="l9-contract-converge-"))
        self.origin = base / "origin.git"
        self.work = base / "website-bot"
        git(
            base, "init", "--quiet", "--bare", "--initial-branch=main", str(self.origin)
        )
        git(base, "init", "--quiet", "--initial-branch=main", str(self.work))
        git(self.work, "config", "user.email", "test@example.invalid")
        git(self.work, "config", "user.name", "test")
        git(self.work, "remote", "add", "origin", str(self.origin))
        (self.work / PIN_FILE).parent.mkdir(parents=True)
        (self.work / PIN_FILE).write_bytes(WEBSITE_PIN.read_bytes())
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", "website-bot")
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")

    def converge(
        self, document: dict
    ) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        bindings = defaults.resolve(WEBSITE_BOT, self.work)
        assert bindings is not None
        pull = mock.Mock(return_value={"number": 1, "node_id": "PR_NODE"})
        merge = mock.Mock(return_value=(False, "required check(s) not green"))
        with (
            mock.patch.object(converge, "channel_head", return_value=HEAD),
            mock.patch.object(
                converge, "fetch_identity", return_value=identity_from(document)
            ),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
            mock.patch.object(converge, "_open_proposals", return_value=[]),
        ):
            verdicts = converge.converge(bindings, self.work, "token", dry_run=False)
        return verdicts, pull, merge

    def origin_branch(self) -> str | None:
        completed = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{self.BRANCH}"],
            cwd=self.origin,
            text=True,
            capture_output=True,
            check=False,
        )
        return completed.stdout.strip() or None

    def test_a_missing_digest_blocks_and_proposes_nothing(self) -> None:
        verdicts, pull, merge = self.converge(release_document(package_digest=None))
        self.assertEqual([converge.BLOCKED], [v.state for v in verdicts])
        self.assertIn("matches 0 published file", verdicts[0].detail)
        self.assertIsNone(self.origin_branch())
        pull.assert_not_called()
        merge.assert_not_called()

    def test_a_present_digest_moves_sha_version_and_digest_in_one_pr(self) -> None:
        verdicts, pull, merge = self.converge(
            release_document(package_digest=f"sha256:{TREE_DIGEST}")
        )
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        self.assertIs(False, verdicts[0].binding.policy.auto_merge)
        tip = self.origin_branch()
        assert tip is not None
        self.assertEqual(
            [PIN_FILE], git(self.work, "diff", "--name-only", "main", tip).split()
        )
        self.assertEqual(1, int(git(self.work, "rev-list", "--count", f"main..{tip}")))
        written = json.loads(git(self.work, "show", f"{tip}:{PIN_FILE}"))
        before = json.loads(WEBSITE_PIN.read_text(encoding="utf-8"))
        self.assertEqual("0.22.1", written["version"])
        self.assertEqual(COMMIT, written["sha"])
        self.assertEqual(f"sha256:{TREE_DIGEST}", written["package_digest"])
        self.assertEqual(
            {"version", "sha", "package_digest"},
            {key for key in before if before[key] != written[key]},
        )
        pull.assert_called_once()
        self.assertEqual(self.BRANCH, pull.call_args.args[2])
        merge.assert_not_called()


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

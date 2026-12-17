"""Release evidence a contract binding derives beside its pin.

The fixture is a release shaped like l9-graphiti-memory's: a ``SHA256SUMS``
naming a wheel and an sdist, both published as assets with GitHub digests, an
annotated tag, and one successful publish run at the release commit. Every
boundary that leaves the process (``channel_head``, ``fetch_identity``,
``remote._request``) is stubbed; derivation, drift and the rewrite run for
real against a temporary consumer file.
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import apply as writer  # noqa: E402
from l9_bindings import converge, model, remote  # noqa: E402
from l9_bindings import evidence as release_evidence  # noqa: E402

COMMIT = "e" * 40
OLD_COMMIT = "4" * 40
TAG_OBJECT = "7" * 40
WHEEL = "pkg-3.4.10-py3-none-any.whl"
SDIST = "pkg-3.4.10.tar.gz"
WHEEL_SHA = "1" * 64
SDIST_SHA = "2" * 64
RUN_ID = 49393718144
WORKFLOW = ".github/workflows/publish.yml"
BUILD = "SOURCE_DATE_EPOCH=1 bash build.sh <out> at {commit}"


def declaration(**overrides: object) -> dict[str, object]:
    binding: dict[str, object] = {
        "id": "memory",
        "producer": "Quantum-L9/l9-graphiti-memory",
        "channel": "v3",
        "class": "contract",
        "file": "binding.json",
        "artifact": "*.whl",
        "fields": {
            "version": ["expected_package_version", "release_evidence.package_version"],
            "revision": ["source.ref", "release_evidence.memory_sha"],
            "digest": "release_evidence.artifact_sha256",
            "revision_note": {
                "path": "release_evidence.memory_tag",
                "template": "{tag}",
            },
        },
        "evidence": {
            "release_evidence.artifact": {"source": "file.name"},
            "release_evidence.sdist": {"source": "file.name", "match": "*.tar.gz"},
            "release_evidence.sdist_sha256": {
                "source": "file.digest",
                "match": "*.tar.gz",
            },
            "release_evidence.memory_tag_object_sha": {"source": "tag.object"},
            "release_evidence.publish_run": {"source": "run.id", "workflow": WORKFLOW},
            "release_evidence.build": {"template": BUILD},
        },
        "proof": ".github/workflows/memory-cross-repo.yml",
    }
    binding.update(overrides)
    return {
        "schema": "l9.bindings/v1",
        "consumer": "Quantum-L9/Cursor-Governance",
        "bindings": [binding],
    }


def head(object_sha: str | None = TAG_OBJECT) -> remote.ChannelHead:
    return remote.ChannelHead("v3", "v3.4.10", "3.4.10", COMMIT, object_sha)


def identity(
    assets: dict[str, str | None] | None = None,
    files: dict[str, str] | None = None,
) -> remote.ReleaseIdentity:
    return remote.ReleaseIdentity(
        repository="Quantum-L9/l9-graphiti-memory",
        channel="v3",
        tag="v3.4.10",
        version="3.4.10",
        commit=COMMIT,
        files={WHEEL: WHEEL_SHA, SDIST: SDIST_SHA} if files is None else files,
        source="derived",
        release_url="https://example.invalid/release",
        assets={WHEEL: WHEEL_SHA, SDIST: SDIST_SHA, "SHA256SUMS": None}
        if assets is None
        else assets,
    )


def runs(*entries: dict[str, object]) -> tuple[int, bytes]:
    return 200, json.dumps({"workflow_runs": list(entries)}).encode()


def run(identifier: int = RUN_ID, branch: str = "v3.4.10") -> dict[str, object]:
    return {
        "id": identifier,
        "path": WORKFLOW,
        "head_sha": COMMIT,
        "head_branch": branch,
        "conclusion": "success",
    }


PREVIOUS = {
    "expected_package_version": "3.4.8",
    "source": {"ref": OLD_COMMIT, "ref_note": "prose stays a human statement"},
    "release_evidence": {
        "memory_sha": OLD_COMMIT,
        "memory_tag": "v3.4.8",
        "memory_tag_object_sha": "3" * 40,
        "package_version": "3.4.8",
        "artifact": "pkg-3.4.8-py3-none-any.whl",
        "artifact_sha256": "9" * 64,
        "sdist": "pkg-3.4.8.tar.gz",
        "sdist_sha256": "8" * 64,
        "publish_run": 48864958752,
        "build": "SOURCE_DATE_EPOCH=1 bash build.sh <out> at " + OLD_COMMIT,
        "source_date_epoch": 1,
    },
}


class EvidenceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = pathlib.Path(tempfile.mkdtemp())
        self.path = self.directory / "binding.json"
        self.write(PREVIOUS)

    def write(self, document: dict[str, object]) -> None:
        self.path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def evaluate(
        self,
        document: dict[str, object],
        release: remote.ReleaseIdentity | None = None,
        channel: remote.ChannelHead | None = None,
        answer: tuple[int, bytes] | None = None,
    ) -> tuple[converge.Verdict, mock.MagicMock]:
        binding = model.parse(document).bindings[0]
        with (
            mock.patch.object(converge, "channel_head", return_value=channel or head()),
            mock.patch.object(
                converge, "fetch_identity", return_value=release or identity()
            ),
            mock.patch.object(
                remote, "_request", return_value=answer or runs(run())
            ) as request,
        ):
            return converge.evaluate(binding, self.directory, None), request


class DerivedEvidenceTests(EvidenceTestCase):
    def test_every_declared_value_is_derived_from_the_release(self) -> None:
        verdict, request = self.evaluate(declaration())
        self.assertEqual(verdict.state, converge.DRIFTED, verdict.detail)
        self.assertEqual(
            verdict.evidence,
            {
                "release_evidence.artifact": WHEEL,
                "release_evidence.sdist": SDIST,
                "release_evidence.sdist_sha256": SDIST_SHA,
                "release_evidence.memory_tag_object_sha": TAG_OBJECT,
                "release_evidence.publish_run": RUN_ID,
                "release_evidence.build": BUILD.replace("{commit}", COMMIT),
            },
        )
        url = request.call_args.args[0]
        self.assertIn("/repos/Quantum-L9/l9-graphiti-memory/actions/workflows/", url)
        self.assertIn(f"publish.yml/runs?head_sha={COMMIT}", url)

    def test_the_proposal_writes_pin_and_evidence_in_one_rewrite(self) -> None:
        verdict, _ = self.evaluate(declaration())
        binding = verdict.binding
        values = converge._values(verdict)
        before, after = writer.rewrite(
            self.directory, binding, values, verdict.evidence
        )
        written = json.loads(self.path.read_text(encoding="utf-8"))
        evidence = written["release_evidence"]
        self.assertEqual(written["expected_package_version"], "3.4.10")
        self.assertEqual(evidence["artifact"], WHEEL)
        self.assertEqual(evidence["artifact_sha256"], WHEEL_SHA)
        self.assertEqual(evidence["sdist"], SDIST)
        self.assertEqual(evidence["sdist_sha256"], SDIST_SHA)
        self.assertEqual(evidence["memory_tag_object_sha"], TAG_OBJECT)
        # A JSON integer stays an integer: the consumer's readers compare types.
        self.assertEqual(evidence["publish_run"], RUN_ID)
        self.assertIsInstance(evidence["publish_run"], int)
        self.assertEqual(evidence["build"], BUILD.replace("{commit}", COMMIT))
        # What no release fact derives is left exactly as the consumer wrote it.
        self.assertEqual(written["source"]["ref_note"], PREVIOUS["source"]["ref_note"])
        self.assertEqual(evidence["source_date_epoch"], 1)
        self.assertEqual(before["release_evidence.publish_run"], "48864958752")
        self.assertEqual(after["release_evidence.sdist"], SDIST)
        # The rewritten pin now judges converged: nothing is left stale.
        again, _ = self.evaluate(declaration())
        self.assertEqual(again.state, converge.CONVERGED, again.detail)

    def test_a_pin_on_the_release_with_stale_evidence_is_drift(self) -> None:
        # The #2174 shape: version, revision and digest moved, evidence did not.
        current = json.loads(json.dumps(PREVIOUS))
        current["expected_package_version"] = "3.4.10"
        current["source"]["ref"] = COMMIT
        current["release_evidence"].update(
            memory_sha=COMMIT, package_version="3.4.10", memory_tag="v3.4.10"
        )
        self.write(current)
        verdict, _ = self.evaluate(declaration())
        self.assertEqual(verdict.state, converge.DRIFTED)
        self.assertIn("release_evidence.artifact", verdict.detail)

    def test_runs_on_the_release_tag_win_over_branch_runs(self) -> None:
        verdict, _ = self.evaluate(
            declaration(), answer=runs(run(1, "main"), run(RUN_ID))
        )
        self.assertEqual(verdict.state, converge.DRIFTED, verdict.detail)
        assert verdict.evidence is not None
        self.assertEqual(verdict.evidence["release_evidence.publish_run"], RUN_ID)


class RefusalTests(EvidenceTestCase):
    def assertBlocked(self, verdict: converge.Verdict, *needles: str) -> None:
        self.assertEqual(verdict.state, converge.BLOCKED, verdict.detail)
        self.assertIsNone(verdict.evidence)
        for needle in needles:
            self.assertIn(needle, verdict.detail)

    def test_a_file_with_no_release_asset_blocks(self) -> None:
        verdict, _ = self.evaluate(
            declaration(), release=identity(assets={WHEEL: WHEEL_SHA})
        )
        self.assertBlocked(verdict, "release_evidence.sdist", "no release asset")

    def test_an_asset_whose_digest_disagrees_with_the_list_blocks(self) -> None:
        verdict, _ = self.evaluate(
            declaration(),
            release=identity(assets={WHEEL: WHEEL_SHA, SDIST: "3" * 64}),
        )
        self.assertBlocked(verdict, SDIST, "3" * 64, SDIST_SHA)

    def test_a_release_with_no_sdist_digest_blocks(self) -> None:
        verdict, _ = self.evaluate(
            declaration(), release=identity(files={WHEEL: WHEEL_SHA})
        )
        self.assertBlocked(verdict, "'*.tar.gz' matches 0 file(s)")

    def test_a_lightweight_tag_has_no_tag_object_to_record(self) -> None:
        verdict, _ = self.evaluate(declaration(), channel=head(object_sha=None))
        self.assertBlocked(verdict, "memory_tag_object_sha", "lightweight tag")

    def test_no_publish_run_blocks(self) -> None:
        verdict, _ = self.evaluate(declaration(), answer=runs())
        self.assertBlocked(verdict, "publish_run", "0 successful run(s)")

    def test_two_publish_runs_on_the_tag_block(self) -> None:
        verdict, _ = self.evaluate(declaration(), answer=runs(run(1), run(2)))
        self.assertBlocked(verdict, "2 successful run(s)")

    def test_a_run_of_another_workflow_is_not_the_release_run(self) -> None:
        other = {**run(), "path": ".github/workflows/ci.yml"}
        verdict, _ = self.evaluate(declaration(), answer=runs(other))
        self.assertBlocked(verdict, "0 successful run(s)")

    def test_an_evidence_path_absent_from_the_document_blocks(self) -> None:
        current = json.loads(json.dumps(PREVIOUS))
        del current["release_evidence"]["sdist"]
        self.write(current)
        verdict, _ = self.evaluate(declaration())
        self.assertEqual(verdict.state, converge.DRIFTED)
        with self.assertRaises(writer.ApplyError):
            writer.rewrite(
                self.directory,
                verdict.binding,
                converge._values(verdict),
                verdict.evidence,
            )

    def test_a_partial_evidence_set_is_refused_before_writing(self) -> None:
        verdict, _ = self.evaluate(declaration())
        assert verdict.evidence is not None
        partial = dict(verdict.evidence)
        del partial["release_evidence.sdist_sha256"]
        text = self.path.read_text(encoding="utf-8")
        with self.assertRaisesRegex(writer.ApplyError, "sdist_sha256"):
            writer.rewrite(
                self.directory, verdict.binding, converge._values(verdict), partial
            )
        self.assertEqual(self.path.read_text(encoding="utf-8"), text)


class DeclarationTests(unittest.TestCase):
    def refused(self, document: dict[str, object], needle: str) -> None:
        with self.assertRaisesRegex(model.BindingsInvalid, needle):
            model.parse(document)

    def test_the_declaration_parses_in_order(self) -> None:
        binding = model.parse(declaration()).bindings[0]
        self.assertEqual(
            [item.source for item in binding.evidence],
            [
                "file.name",
                "file.name",
                "file.digest",
                "tag.object",
                "run.id",
                "template",
            ],
        )

    def test_evidence_is_a_contract_key_only(self) -> None:
        document = {
            "schema": "l9.bindings/v1",
            "consumer": "o/c",
            "bindings": [
                {
                    "id": "lib",
                    "producer": "o/p",
                    "channel": "v1",
                    "class": "library",
                    "lock": "uv.lock",
                    "package": "p",
                    "refresh": "uv lock --upgrade-package {package}",
                    "evidence": {"a.b": {"source": "tag.object"}},
                }
            ],
        }
        self.refused(document, "contract binding only")

    def test_one_path_has_one_source(self) -> None:
        self.refused(
            declaration(evidence={"source.ref": {"source": "tag.object"}}),
            "already written by a field",
        )

    def test_a_constant_template_is_not_evidence(self) -> None:
        self.refused(
            declaration(evidence={"a.b": {"template": "constant"}}),
            "names no release token",
        )

    def test_an_unknown_template_token_is_refused(self) -> None:
        self.refused(
            declaration(evidence={"a.b": {"template": "{epoch}"}}),
            "unknown token",
        )

    def test_a_run_source_names_its_workflow(self) -> None:
        self.refused(
            declaration(evidence={"a.b": {"source": "run.id"}}),
            "names a workflow",
        )

    def test_an_unknown_source_is_refused(self) -> None:
        self.refused(
            declaration(evidence={"a.b": {"source": "pypi.sdist"}}),
            "must be one of",
        )

    def test_a_file_source_needs_a_pattern(self) -> None:
        document = declaration(evidence={"a.b": {"source": "file.name"}})
        binding = document["bindings"][0]  # type: ignore[index]
        del binding["artifact"]
        del binding["fields"]["digest"]
        self.refused(document, "needs match, or the binding's artifact")


class WithoutEvidenceTests(EvidenceTestCase):
    def test_a_binding_without_evidence_is_unchanged(self) -> None:
        document = declaration()
        del document["bindings"][0]["evidence"]  # type: ignore[index]
        verdict, request = self.evaluate(document)
        self.assertEqual(verdict.state, converge.DRIFTED)
        self.assertIsNone(verdict.evidence)
        request.assert_not_called()
        before, after = writer.rewrite(
            self.directory, verdict.binding, converge._values(verdict)
        )
        self.assertEqual(set(after), {"version", "revision", "digest", "revision_note"})
        written = json.loads(self.path.read_text(encoding="utf-8"))
        # The evidence block is the consumer's: untouched without a declaration.
        self.assertEqual(written["release_evidence"]["sdist"], "pkg-3.4.8.tar.gz")
        self.assertEqual(written["release_evidence"]["publish_run"], 48864958752)


class ReleaseAssetTests(unittest.TestCase):
    def test_identity_records_each_asset_and_its_github_digest(self) -> None:
        release = {
            "html_url": "u",
            "assets": [
                {"name": WHEEL, "digest": f"sha256:{WHEEL_SHA}", "url": "a"},
                {"name": "SHA256SUMS", "url": "b"},
            ],
        }
        sums = f"{WHEEL_SHA}  {WHEEL}\n".encode()

        def asset(_release: dict, name: str, _token: str | None) -> bytes | None:
            return sums if name == "SHA256SUMS" else None

        with (
            mock.patch.object(remote, "_release", return_value=release),
            mock.patch.object(remote, "_asset", side_effect=asset),
        ):
            found = remote.fetch_identity("o/r", head())
        self.assertEqual(found.assets, {WHEEL: WHEEL_SHA, "SHA256SUMS": None})
        self.assertEqual(found.files, {WHEEL: WHEEL_SHA})

    def test_derive_needs_no_network_without_a_run_source(self) -> None:
        document = declaration(
            evidence={
                "release_evidence.sdist": {"source": "file.name", "match": "*.gz"}
            }
        )
        binding = model.parse(document).bindings[0]
        with mock.patch.object(remote, "_request") as request:
            derived = release_evidence.derive(binding, head(), identity(), None)
        request.assert_not_called()
        self.assertEqual(derived, {"release_evidence.sdist": SDIST})


if __name__ == "__main__":
    unittest.main()

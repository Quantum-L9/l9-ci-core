from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / ".github/actions/render-publication/render.py"
spec = importlib.util.spec_from_file_location("render_publication", MODULE_PATH)
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def gate_document(status: str, *, reasons: list[str] | None = None) -> dict:
    blocking = ["f-1"] if status == "fail" else []
    unresolved = ["f-2"] if status == "incomplete" else []
    return {
        "schema": "l9.gate-result/v1",
        "schema_version": "1.0.0",
        "status": status,
        "blocking_finding_ids": blocking,
        "unresolved_finding_ids": unresolved,
        "fatal_provider_ids": [],
        "incomplete_provider_ids": [],
        "reasons": reasons or [],
        "summary": {
            "blocking_count": len(blocking),
            "unresolved_count": len(unresolved),
            "fatal_provider_count": 0,
            "incomplete_provider_count": 0,
        },
    }


class RenderPublicationTests(unittest.TestCase):
    def environment(
        self,
        workspace: Path,
        payload: Path,
        gate: Path,
        output: Path,
        **overrides: str,
    ) -> dict[str, str]:
        values = {
            "GITHUB_WORKSPACE": str(workspace),
            "L9_AGENT_PAYLOAD": str(payload),
            "L9_GATE_RESULT": str(gate),
            "L9_PROFILE": "pr_fast",
            "L9_MODE": "blocking",
            "L9_PROVIDER": "semgrep",
            "L9_SDK_REVISION": "a" * 40,
            "L9_GOVERNANCE_DIGEST": "b" * 64,
            "L9_REPOSITORY_REVISION": "c" * 40,
            "L9_WORKFLOW_RESULT": "success",
            "L9_RUN_URL": "https://github.example/run/1",
            "L9_ARTIFACT_URL": "https://github.example/artifact/1",
            "L9_PUBLICATION_OUTPUT": str(output),
        }
        values.update(overrides)
        return values

    def render(self, status: str, *, mode: str = "blocking") -> dict:
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            payload = workspace / "agent-review-payload.json"
            gate = workspace / "gate-result.json"
            output = workspace / "publication.json"
            payload.write_text(
                json.dumps(
                    {
                        "title": "L9 review",
                        "summary": "SDK-generated summary",
                        "annotations": [
                            {
                                "path": "src/example.py",
                                "start_line": 4,
                                "end_line": 4,
                                "annotation_level": "warning",
                                "message": "SDK-generated annotation",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            gate.write_text(
                json.dumps(gate_document(status, reasons=["canonical reason"])),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                self.environment(
                    workspace,
                    payload,
                    gate,
                    output,
                    L9_MODE=mode,
                ),
                clear=True,
            ):
                result = module.main()
            self.assertEqual(0, result)
            return json.loads(output.read_text(encoding="utf-8"))

    def test_pass_is_success(self) -> None:
        publication = self.render("pass")
        self.assertEqual("success", publication["conclusion"])
        self.assertEqual("pass", publication["metadata"]["gate_status"])

    def test_blocking_gate_fail_is_failure(self) -> None:
        publication = self.render("fail", mode="blocking")
        self.assertEqual("failure", publication["conclusion"])
        self.assertIn("canonical reason", publication["output"]["summary"])

    def test_advisory_gate_fail_is_neutral(self) -> None:
        publication = self.render("fail", mode="advisory")
        self.assertEqual("neutral", publication["conclusion"])

    def test_incomplete_and_invalid_block_in_blocking_mode(self) -> None:
        self.assertEqual("failure", self.render("incomplete")["conclusion"])
        self.assertEqual("failure", self.render("invalid")["conclusion"])

    def test_infrastructure_failure_dominates(self) -> None:
        self.assertEqual(
            "failure",
            module.publication_conclusion("blocking", "failure", "pass"),
        )
        self.assertEqual(
            "neutral",
            module.publication_conclusion("advisory", "failure", "pass"),
        )

    def test_a_timed_out_or_cancelled_analysis_never_passes(self) -> None:
        # A job that exceeds its timeout-minutes is cancelled (or fails); even a
        # gate verdict of "pass" written before the stall cannot publish success.
        for mode in ("blocking", "advisory"):
            with self.subTest(mode=mode):
                self.assertEqual(
                    "cancelled",
                    module.publication_conclusion(mode, "cancelled", "pass"),
                )
        self.assertEqual(
            "failure", module.publication_conclusion("blocking", "failure", "pass")
        )

    def test_malformed_gate_result_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            payload = workspace / "payload.json"
            gate = workspace / "gate.json"
            output = workspace / "out.json"
            payload.write_text("{}\n", encoding="utf-8")
            gate.write_text('{"status":"pass"}\n', encoding="utf-8")
            with patch.dict(
                os.environ,
                self.environment(workspace, payload, gate, output),
                clear=True,
            ):
                self.assertEqual(2, module.main())

    def test_summary_mismatch_fails_closed(self) -> None:
        document = gate_document("fail")
        document["summary"]["blocking_count"] = 0
        with self.assertRaises(module.PublicationError):
            module.validate_gate_result(document)

    def test_annotations_are_bounded(self) -> None:
        annotations = [
            {"path": f"src/{index}.py", "line": 1, "message": "message"}
            for index in range(75)
        ]
        self.assertEqual(
            50, len(module.extract_annotations({"annotations": annotations}))
        )


# --- Campaign ci-core-analyze-01 lane L11 (F11): gate-result 1.0.0 and 1.1.0 --

# Real gate results, not hand-written.
#
# Input: the canonical finding bundle of Core's own self-analysis, GitHub
# Actions run 46728391130 (workflow "Core self analysis", push to main at
# 11f22a7e99710c058cd3823b14e6d7e1daa234f7), artifact
# l9-semgrep-self-semgrep-46728391130-1 (id 15531112740),
# l9/self-semgrep/finding-bundle.json (l9.finding-bundle/v1 1.0.0, one
# finding). Nothing needed redacting: a gate result carries ids and counts only.
#
# GATE_RESULT_1_0_0 is that run's own l9/self-semgrep/gate-result.json, written
# by Core's self SDK pin.
# GATE_RESULT_1_1_0 is the same bundle evaluated by l9-ci-sdk
# 7de738e9d33193f2ca72bbd6f8de4d1b92f5011c (#149 merge, which carries #147,
# gate-result schema_version 1.1.0 with reason_details, ADR 0025):
#   git -C l9-ci-sdk archive 7de738e9 | tar -x -C sdk-7de738e9
#   pip install -r sdk-7de738e9/requirements.txt
#   l9-ci gate evaluate --bundle finding-bundle.json \
#     --output gate-1.1.0.json --format json        # (sdk-7de738e9 on sys.path)
GATE_RESULT_1_0_0 = {
    "blocking_finding_ids": [],
    "fatal_provider_ids": [],
    "incomplete_provider_ids": [],
    "reasons": [],
    "schema": "l9.gate-result/v1",
    "schema_version": "1.0.0",
    "status": "pass",
    "summary": {
        "blocking_count": 0,
        "fatal_provider_count": 0,
        "incomplete_provider_count": 0,
        "unresolved_count": 0,
    },
    "unresolved_finding_ids": [],
}
GATE_RESULT_1_1_0 = {
    "blocking_finding_ids": [],
    "fatal_provider_ids": [],
    "incomplete_provider_ids": [],
    "reason_details": [],
    "reasons": [],
    "schema": "l9.gate-result/v1",
    "schema_version": "1.1.0",
    "status": "pass",
    "summary": {
        "blocking_count": 0,
        "fatal_provider_count": 0,
        "incomplete_provider_count": 0,
        "unresolved_count": 0,
    },
    "unresolved_finding_ids": [],
}
# sha256 of the publication bytes main's render.py (11f22a7) writes for
# GATE_RESULT_1_0_0 with the payload and environment of render_bytes below.
MAIN_1_0_0_PUBLICATION_SHA256 = (
    "398ed769d2246907801d5b1f77c91862f76127b3965f15c8e6fa321cf874d5cc"
)
UNSUPPORTED_SCHEMA_VERSION = "gate result has unsupported schema version"


class L11GateSchemaVersionTests(unittest.TestCase):
    """Lane L11 (F11): render-publication reads gate-result 1.0.0 and 1.1.0.

    Spec: docs/campaigns/ci-core-analyze-01/lanes/L11-render-gate-schema.md
    (tests first, by the auditor). Exactly {"1.0.0", "1.1.0"} are accepted;
    every other value, a missing value and a non-string are refused with the
    existing PublicationError message. 1.0.0 renders byte-identically to main.
    """

    def render_bytes(self, document: dict) -> tuple[int, bytes]:
        import contextlib  # noqa: PLC0415
        import io  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            payload = workspace / "payload.json"
            gate = workspace / "gate.json"
            output = workspace / "out.json"
            payload.write_text(
                json.dumps(
                    {
                        "title": "L9 review",
                        "summary": "SDK-generated summary",
                        "annotations": [
                            {
                                "path": "src/example.py",
                                "start_line": 4,
                                "end_line": 4,
                                "annotation_level": "warning",
                                "message": "SDK-generated annotation",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            gate.write_text(json.dumps(document), encoding="utf-8")
            environment = RenderPublicationTests.environment(
                self, workspace, payload, gate, output
            )
            with (
                patch.dict(os.environ, environment, clear=True),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                result = module.main()
            return result, output.read_bytes() if output.exists() else b""

    def test_l11_real_1_1_0_gate_result_is_accepted(self) -> None:
        self.assertEqual("pass", module.validate_gate_result(dict(GATE_RESULT_1_1_0)))

    def test_l11_real_1_1_0_gate_result_renders(self) -> None:
        result, data = self.render_bytes(GATE_RESULT_1_1_0)
        self.assertEqual(0, result)
        publication = json.loads(data)
        self.assertEqual("success", publication["conclusion"])
        self.assertEqual("pass", publication["metadata"]["gate_status"])

    def test_l11_1_0_0_renders_byte_identically_to_main(self) -> None:
        import hashlib  # noqa: PLC0415

        result, data = self.render_bytes(GATE_RESULT_1_0_0)
        self.assertEqual(0, result)
        self.assertEqual(
            MAIN_1_0_0_PUBLICATION_SHA256, hashlib.sha256(data).hexdigest()
        )

    def test_l11_other_versions_are_refused_with_the_existing_error(self) -> None:
        cases: dict[str, object] = {
            "1.2.0": "1.2.0",
            "2.0.0": "2.0.0",
            "empty": "",
            "int 1": 1,
        }
        for name, version in cases.items():
            with self.subTest(version=name):
                document = dict(GATE_RESULT_1_1_0, schema_version=version)
                with self.assertRaises(module.PublicationError) as raised:
                    module.validate_gate_result(document)
                self.assertEqual(UNSUPPORTED_SCHEMA_VERSION, str(raised.exception))
        with self.subTest(version="missing"):
            document = {
                k: v for k, v in GATE_RESULT_1_1_0.items() if k != "schema_version"
            }
            with self.assertRaises(module.PublicationError) as raised:
                module.validate_gate_result(document)
            self.assertEqual(UNSUPPORTED_SCHEMA_VERSION, str(raised.exception))


if __name__ == "__main__":
    unittest.main()

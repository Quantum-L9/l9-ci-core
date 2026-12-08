"""C2 audit replay benchmark: dry-run golden, no network, evidence-only scoring.

The dry run answers every provider from recorded fixtures. These tests pin its
output byte for byte, prove it opens no socket, and prove that a model finding
counts only when it matches a confirmed finding with an executable witness.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from audit_replay import corpus, providers, replay, scoring  # noqa: E402

MANIFEST = (
    ROOT / "docs/campaigns/12-08-26/conformance-auditor/C2-corpus/manifest.v1.json"
)

GOLDEN = """\
#### Audit replay: corpus 2026-12-08.1, 2 cases, mode dry-run

DRY RUN: provider rows replay recorded fixture responses. They test the harness \
and are not measurements of any provider.

| Arm | Witnessed | Matched | Unique | Missed | False positives | Unwitnessed \
| Cost (USD) | Wall (s) | Avoided repair |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| ci | 2 | 1 | 0 | 1 | n/a | 0 | 0.000000 | 819.0 (+1 unknown) | not recorded |
| ci+deepseek | 2 | 2 | 1 | 0 | 1 | 0 | 0.084744 | 869.0 (+1 unknown) \
| not recorded |
| ci+mistral | 2 | 1 | 0 | 1 | 2 | 0 | 0.029250 | 840.0 (+1 unknown) \
| not recorded |
"""


def _run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = replay.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def _no_network(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("the dry run opened a network connection")


def _document() -> dict[str, object]:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


class DryRunTests(unittest.TestCase):
    def test_dry_run_matches_golden_without_any_socket(self) -> None:
        with (
            mock.patch.object(socket, "socket", _no_network),
            mock.patch.object(socket, "create_connection", _no_network),
            mock.patch("urllib.request.urlopen", _no_network),
        ):
            code, out, err = _run("--corpus", str(MANIFEST))
        self.assertEqual(code, 0, err)
        self.assertEqual(out, GOLDEN)

    def test_dry_run_is_the_default_and_is_deterministic(self) -> None:
        first = _run("--corpus", str(MANIFEST), "--format", "json")
        second = _run("--corpus", str(MANIFEST), "--dry-run", "--format", "json")
        self.assertEqual(first, second)
        payload = json.loads(first[1])
        self.assertEqual(payload["mode"], "dry-run")
        arms = {arm["arm"]: arm for arm in payload["arms"]}
        self.assertEqual(arms["ci"]["matched_ids"], ["cg-1612-a5/F1"])
        self.assertEqual(
            arms["ci+deepseek"]["matched_ids"], ["cg-1612-a5/F1", "cg-1613-a2/F1"]
        )
        self.assertEqual(arms["ci+deepseek"]["unique_reproducible"], 1)
        self.assertEqual(arms["ci+mistral"]["unique_reproducible"], 0)


class ScoringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.case = {c.id: c for c in corpus.load(MANIFEST).cases}["cg-1613-a2"]

    def _score(self, *findings: tuple[str, str]) -> scoring.CaseScore:
        return scoring.score(
            self.case,
            tuple(providers.ModelFinding(subject=s, claim=c) for s, c in findings),
        )

    def test_matching_claim_on_the_subject_is_a_true_positive(self) -> None:
        result = self._score(("CANONICAL_LAW.md", "Heading omits item 3."))
        self.assertEqual(result.matched, ("F1",))
        self.assertEqual(result.false_positives, ())

    def test_a_correctness_claim_never_counts(self) -> None:
        result = self._score(("CANONICAL_LAW.md", "The change is correct."))
        self.assertEqual(result.matched, ())
        self.assertEqual(len(result.false_positives), 1)

    def test_right_words_on_the_wrong_subject_are_a_false_positive(self) -> None:
        result = self._score(("AGENTS.md", "item 3 is missing"))
        self.assertEqual(result.matched, ())
        self.assertEqual(len(result.false_positives), 1)

    def test_an_unconfirmed_finding_is_a_false_positive(self) -> None:
        result = self._score(("tools/other.py", "possible race"))
        self.assertEqual(len(result.false_positives), 1)

    def test_a_repeated_match_is_a_duplicate_not_a_second_finding(self) -> None:
        result = self._score(
            ("CANONICAL_LAW.md", "item 3"), ("./CANONICAL_LAW.md", "items 2 and 3")
        )
        self.assertEqual(result.matched, ("F1",))
        self.assertEqual(result.duplicates, 1)

    def test_a_finding_without_a_witness_is_never_a_true_positive(self) -> None:
        document = _document()
        cases = document["cases"]
        assert isinstance(cases, list)
        cases[1]["findings"][0]["witness"] = None
        case = corpus.parse(document).cases[1]
        result = scoring.score(
            case, (providers.ModelFinding("CANONICAL_LAW.md", "item 3"),)
        )
        self.assertEqual(result.matched, ())
        self.assertEqual(result.unwitnessed, ("F1",))


class CorpusTests(unittest.TestCase):
    def test_seeded_corpus_carries_real_coordinates(self) -> None:
        loaded = corpus.load(MANIFEST)
        self.assertTrue(loaded.selection_rule)
        self.assertEqual({c.pr for c in loaded.cases}, {1612, 1613})
        for case in loaded.cases:
            for finding in case.findings:
                self.assertIsNotNone(finding.witness)

    def _refused(self, mutate: object) -> None:
        document = copy.deepcopy(_document())
        assert callable(mutate)
        mutate(document)
        with self.assertRaises(corpus.CorpusError):
            corpus.parse(document)

    def test_short_sha_is_refused(self) -> None:
        self._refused(lambda d: d["cases"][0].update(audited_head="207e442"))

    def test_missing_selection_rule_is_refused(self) -> None:
        self._refused(lambda d: d.pop("selection_rule"))

    def test_wrong_schema_is_refused(self) -> None:
        self._refused(lambda d: d.update(schema="l9.audit-replay-corpus.v0"))

    def test_witness_without_a_test_is_refused(self) -> None:
        self._refused(
            lambda d: d["cases"][0]["findings"][0]["witness"].update(tests=[])
        )

    def test_duplicate_case_is_refused(self) -> None:
        self._refused(lambda d: d["cases"].append(copy.deepcopy(d["cases"][0])))


class ConfinementTests(unittest.TestCase):
    def test_a_path_outside_the_allowed_roots_is_refused(self) -> None:
        with self.assertRaises(corpus.CorpusError):
            corpus.confined(Path("/etc/hostname"))
        code, _, err = _run("--corpus", "/etc/hostname")
        self.assertEqual(code, 2)
        self.assertIn("outside Core", err)

    def test_a_checkout_outside_the_allowed_roots_is_refused(self) -> None:
        code, _, err = _run(
            "--corpus", str(MANIFEST), "--live", "--checkout", "o/r=/etc"
        )
        self.assertEqual(code, 2)
        self.assertIn("outside Core", err)

    def test_diff_refuses_a_revision_that_is_not_a_full_sha(self) -> None:
        case = corpus.load(MANIFEST).cases[0]
        forged = corpus.Case(
            id=case.id,
            repository=case.repository,
            pr=case.pr,
            base_sha="--output=/tmp/x",
            audited_head=case.audited_head,
            verdict_url=case.verdict_url,
            ci_wall_seconds=case.ci_wall_seconds,
            findings=case.findings,
        )
        with self.assertRaises(corpus.CorpusError):
            replay._diff(forged, {case.repository: ROOT})


class LiveModeTests(unittest.TestCase):
    def test_live_without_a_credential_is_blocked(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, err = _run(
                "--corpus",
                str(MANIFEST),
                "--live",
                "--checkout",
                f"Quantum-L9/Cursor-Governance={ROOT}",
            )
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("DEEPSEEK_API_KEY is not bound", err)

    def test_live_without_a_checkout_is_refused(self) -> None:
        code, _, err = _run("--corpus", str(MANIFEST), "--live")
        self.assertEqual(code, 2)
        self.assertIn("--checkout", err)

    def test_live_adapter_parses_the_chat_completion_shape(self) -> None:
        config = providers.load_configs(replay.DEFAULT_PROVIDERS)["mistral"]
        payload = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {"findings": [{"subject": "a.py", "claim": "x"}]}
                        )
                    }
                }
            ],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        }
        sent: list[object] = []

        class _Reply(io.BytesIO):
            def __enter__(self) -> _Reply:
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

        def _urlopen(request: object, timeout: float) -> _Reply:
            sent.append(request)
            return _Reply(json.dumps(payload).encode("utf-8"))

        with (
            mock.patch.dict(os.environ, {config.credential_env: "FAKE-NOT-A-SECRET-1"}),
            mock.patch("urllib.request.urlopen", _urlopen),
        ):
            adapter = providers.LiveChatProvider(config)
            response = adapter.review(
                providers.ReviewRequest("c", "o/r", 1, "0" * 40, "1" * 40, "diff")
            )
        self.assertEqual(response.findings, (providers.ModelFinding("a.py", "x"),))
        self.assertEqual((response.prompt_tokens, response.completion_tokens), (7, 3))
        body = json.loads(sent[0].data)  # type: ignore[attr-defined]
        self.assertEqual(body["model"], config.model)
        self.assertEqual(body["response_format"], {"type": "json_object"})


if __name__ == "__main__":
    unittest.main()

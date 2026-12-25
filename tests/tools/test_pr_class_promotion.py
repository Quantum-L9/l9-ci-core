"""CI-CLASS promotion readiness and the mode-flip gate (tools/pr_class_promotion.py).

Spec: docs/campaigns/ci-core-analyze-01/lanes/CI-LAT-4.md, built on CI-CLASS
spec section 8 and SHADOW-MISMATCH-COUNTER.md.

The evidence is a shadow-mismatch snapshot in the counter's own schema, tallied
by the counter's own ``tally``, so a change to how the counter counts changes
these verdicts rather than drifting from them. Every criterion has a test that
fails it alone and gets ``HOLD``; one fixture satisfies all of them and gets
``PROMOTE``. ``CoreConfigurationGateTests`` runs the gate over Core's shipped
``.l9/pr-classes.json``: a repository at ``mode: on`` without a PROMOTE receipt
fails this pull request.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import pr_class  # noqa: E402
import pr_class_promotion as promotion  # noqa: E402
import shadow_mismatch as counter  # noqa: E402

REPO = "Quantum-L9/Example"
NOW = "2026-12-10T12:00:00Z"
SPEC_TEXT = promotion.SPEC.read_text(encoding="utf-8")


def _at(hours_before_now: float) -> str:
    stamp = datetime.strptime(NOW, counter.UTC_FORMAT).replace(tzinfo=timezone.utc)
    return (stamp - timedelta(hours=hours_before_now)).strftime(counter.UTC_FORMAT)


def config(mode: str = "shadow", kill_switch: Any = False) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schema": pr_class.SCHEMA,
        "repositories": {
            REPO: {
                "mode": mode,
                "docs_allowlist": ["docs/**"],
                "code_docs": [],
                "test_roots": ["tests/**"],
                "audit_intensity": {"default": "standard", "rules": []},
            }
        },
    }
    if kill_switch is not None:
        doc["kill_switch"] = kill_switch
    return doc


def record(n: int, verdict: str = "clean", hours_before_now: float = 1.0) -> dict:
    return {
        "repository": REPO,
        "run": 1000 + n,
        "event": "pull_request",
        "pr": [n],
        "head": f"{n:040x}",
        "created": _at(hours_before_now),
        "class": "docs",
        "mode": "shadow",
        "verdict": verdict,
        "reasons": [],
    }


def snapshot(
    prs: int = 10,
    window_hours: float = 50.0,
    extra: list[dict] | None = None,
    scanned_hours_before_now: float = 1.0,
) -> dict[str, Any]:
    """``prs`` clean docs PRs spread over ``window_hours``, plus ``extra``."""

    step = window_hours / max(prs - 1, 1)
    runs = [record(i + 1, hours_before_now=2 + i * step) for i in range(prs)]
    runs += extra or []
    return {
        "schema": counter.SNAPSHOT_SCHEMA,
        "scanned": _at(scanned_hours_before_now),
        "runs": runs,
        "folded": {},
    }


def judge(
    cfg: dict | None = None,
    snap: dict | None | str = "default",
    spec_text: str | None = SPEC_TEXT,
) -> promotion.Readiness:
    evidence = snapshot() if snap == "default" else snap
    return promotion.evaluate(REPO, cfg or config(), evidence, NOW, spec_text)


class LiftedThresholdTests(unittest.TestCase):
    """Founder, 2026-12-25: no number of documentation-only pull requests, and no
    window, is needed to leave ``shadow``. What was recorded still counts."""

    def test_no_recorded_run_no_longer_holds(self) -> None:
        self.assertEqual((0, 0), (counter.EXIT_DOCS, counter.EXIT_HOURS))
        for snap in (snapshot(prs=0), snapshot(prs=1)):
            with self.subTest(runs=len(snap["runs"])):
                verdict = judge(snap=snap)
                self.assertEqual(promotion.PROMOTE, verdict.verdict, verdict.lines())

    def test_a_mismatch_or_an_unknown_still_holds(self) -> None:
        for kind, criterion in (
            ("mismatch", "zero_mismatches"),
            ("unknown", "zero_unknowns"),
        ):
            with self.subTest(kind=kind):
                snap = snapshot(prs=0, extra=[record(9, verdict=kind)])
                verdict = judge(snap=snap)
                self.assertEqual(promotion.HOLD, verdict.verdict)
                self.assertEqual([criterion], verdict.failed())

    def test_missing_or_stale_evidence_still_holds(self) -> None:
        stale = snapshot(prs=0, scanned_hours_before_now=promotion.FRESH_HOURS + 1)
        self.assertIn("evidence_present", judge(snap=None).failed())
        self.assertEqual(["evidence_fresh"], judge(snap=stale).failed())


@unittest.mock.patch.object(counter, "EXIT_DOCS", 10)
@unittest.mock.patch.object(counter, "EXIT_HOURS", 48)
class ReadinessTests(unittest.TestCase):
    def assertHoldOn(self, verdict: promotion.Readiness, criterion: str) -> None:
        self.assertEqual(verdict.verdict, promotion.HOLD, verdict.lines())
        self.assertEqual(verdict.failed(), [criterion], verdict.lines())

    def test_every_criterion_evidenced_promotes(self) -> None:
        verdict = judge()
        self.assertEqual(verdict.verdict, promotion.PROMOTE, verdict.lines())
        self.assertEqual([c.name for c in verdict.criteria], list(promotion.CRITERIA))
        self.assertEqual(verdict.failed(), [])

    def test_missing_evidence_holds(self) -> None:
        verdict = judge(snap=None)
        self.assertEqual(verdict.verdict, promotion.HOLD)
        self.assertIn("evidence_present", verdict.failed())
        self.assertEqual(
            set(verdict.failed()),
            {
                "evidence_present",
                "evidence_fresh",
                "shadow_window",
                "clean_docs_prs",
                "zero_mismatches",
                "zero_unknowns",
            },
        )

    def test_a_repository_not_in_shadow_holds(self) -> None:
        for mode in ("off", "on"):
            with self.subTest(mode=mode):
                self.assertHoldOn(judge(cfg=config(mode=mode)), "shadow_mode")
        unlisted = config()
        unlisted["repositories"] = {}
        verdict = judge(cfg=unlisted)
        self.assertEqual(verdict.verdict, promotion.HOLD)
        self.assertIn("shadow_mode", verdict.failed())

    def test_stale_evidence_holds(self) -> None:
        stale = snapshot(scanned_hours_before_now=promotion.FRESH_HOURS + 1)
        self.assertHoldOn(judge(snap=stale), "evidence_fresh")

    def test_evidence_scanned_after_the_evaluation_holds(self) -> None:
        self.assertHoldOn(
            judge(snap=snapshot(scanned_hours_before_now=-1)), "evidence_fresh"
        )

    def test_a_short_shadow_window_holds(self) -> None:
        self.assertHoldOn(judge(snap=snapshot(window_hours=47.0)), "shadow_window")

    def test_too_few_clean_docs_prs_holds(self) -> None:
        self.assertHoldOn(
            judge(snap=snapshot(prs=9, window_hours=50.0)), "clean_docs_prs"
        )

    def test_re_runs_of_one_pr_count_once(self) -> None:
        snap = snapshot(prs=9, window_hours=50.0)
        rerun = record(9, hours_before_now=1.5)
        rerun["run"] = 5000
        snap["runs"].append(rerun)
        self.assertHoldOn(judge(snap=snap), "clean_docs_prs")

    def test_one_mismatch_holds(self) -> None:
        snap = snapshot(extra=[record(99, verdict="mismatch")])
        self.assertHoldOn(judge(snap=snap), "zero_mismatches")

    def test_one_unknown_holds(self) -> None:
        snap = snapshot(extra=[record(99, verdict="unknown")])
        self.assertHoldOn(judge(snap=snap), "zero_unknowns")

    def test_a_folded_mismatch_still_holds(self) -> None:
        snap = snapshot(extra=[record(99, verdict="mismatch", hours_before_now=90)])
        folded, window = counter.fold({}, snap["runs"], NOW)
        snap = {**snap, "runs": window, "folded": folded}
        verdict = judge(snap=snap)
        self.assertIn("zero_mismatches", verdict.failed())
        self.assertEqual(verdict.verdict, promotion.HOLD)

    def test_the_kill_switch_on_holds(self) -> None:
        self.assertHoldOn(judge(cfg=config(kill_switch=True)), "kill_switch")

    def test_a_missing_kill_switch_holds(self) -> None:
        for value in (None, "false", 0):
            with self.subTest(kill_switch=value):
                self.assertHoldOn(judge(cfg=config(kill_switch=value)), "kill_switch")

    def test_an_undocumented_rollback_holds(self) -> None:
        self.assertHoldOn(judge(spec_text=None), "rollback_documented")
        for marker in promotion.ROLLBACK_MARKERS:
            with self.subTest(marker=marker):
                text = SPEC_TEXT.replace(marker, "")
                self.assertHoldOn(judge(spec_text=text), "rollback_documented")

    def test_a_fallback_that_does_not_fail_closed_holds(self) -> None:
        lean = pr_class.Result(pr_class="docs", mode="on", lean=True)
        with unittest.mock.patch.object(pr_class, "classify", return_value=lean):
            self.assertHoldOn(judge(), "fail_closed_fallback")

    def test_the_real_fallback_fails_closed(self) -> None:
        criterion = promotion._fail_closed(config(), REPO)
        self.assertTrue(criterion.ok, criterion.evidence)

    def test_another_repositorys_evidence_does_not_count(self) -> None:
        snap = snapshot()
        for run in snap["runs"]:
            run["repository"] = "Quantum-L9/Other"
        verdict = judge(snap=snap)
        self.assertEqual(verdict.verdict, promotion.HOLD)
        self.assertIn("clean_docs_prs", verdict.failed())


class EvidenceTests(unittest.TestCase):
    def test_no_text_is_no_evidence(self) -> None:
        self.assertIsNone(promotion.read_evidence(None))
        self.assertIsNone(promotion.read_evidence("  "))
        self.assertIsNone(promotion.read_evidence("an issue body with no snapshot"))

    def test_an_issue_body_and_bare_json_read_the_same(self) -> None:
        snap = snapshot()
        body = f"text\n<!-- l9-shadow-snapshot {json.dumps(snap)} -->\n"
        self.assertEqual(promotion.read_evidence(body), snap)
        self.assertEqual(promotion.read_evidence(json.dumps(snap)), snap)

    def test_a_superseded_snapshot_schema_is_no_evidence(self) -> None:
        old = {"schema": "l9.shadow-mismatch-snapshot/v1", "runs": [], "scanned": NOW}
        self.assertIsNone(promotion.read_evidence(json.dumps(old)))
        self.assertEqual(judge(snap=None).verdict, promotion.HOLD)

    def test_evidence_is_read_only_through_the_counter(self) -> None:
        """CI-LAT-6-SHADOW may change how evidence is stored; only the counter parses it."""
        snap = snapshot()
        with unittest.mock.patch.object(
            counter, "snapshot_of", return_value=snap
        ) as reader:
            self.assertIs(promotion.read_evidence("any body"), snap)
        reader.assert_called_once()

    def test_a_malformed_snapshot_is_refused(self) -> None:
        with self.assertRaises(promotion.PromotionError):
            promotion.read_evidence('<!-- l9-shadow-snapshot {"schema": "x"} -->')


class CliTests(unittest.TestCase):
    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = promotion.main(list(args))
        return code, out.getvalue()

    def test_evaluate_prints_the_evidence_and_one_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            cfg = Path(scratch) / "pr-classes.json"
            cfg.write_text(json.dumps(config()), encoding="utf-8")
            evidence = Path(scratch) / "issue.md"
            evidence.write_text(
                f"<!-- l9-shadow-snapshot {json.dumps(snapshot())} -->",
                encoding="utf-8",
            )
            receipts = Path(scratch) / "receipts"
            code, out = self.run_cli(
                "evaluate", "--repository", REPO, "--config", str(cfg),
                "--evidence", str(evidence), "--now", NOW,
                "--record", "--receipts", str(receipts),
            )  # fmt: skip
            self.assertEqual(code, 0, out)
            self.assertEqual(out.count("VERDICT: "), 1)
            self.assertIn("VERDICT: PROMOTE", out)
            for name in promotion.CRITERIA:
                self.assertIn(f"[ok] {name}: ", out)
            written = promotion.receipt_path(REPO, receipts)
            self.assertTrue(written.is_file())
            self.assertEqual(json.loads(written.read_text())["verdict"], "PROMOTE")

    def test_evaluate_without_evidence_holds_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            cfg = Path(scratch) / "pr-classes.json"
            cfg.write_text(json.dumps(config()), encoding="utf-8")
            receipts = Path(scratch) / "receipts"
            code, out = self.run_cli(
                "evaluate", "--repository", REPO, "--config", str(cfg),
                "--now", NOW, "--record", "--receipts", str(receipts),
            )  # fmt: skip
            self.assertEqual(code, 1)
            self.assertIn("VERDICT: HOLD", out)
            self.assertFalse(receipts.exists())


class CliInputTests(unittest.TestCase):
    """CLI paths stay inside the repository or the temp directory (Sonar S8707)."""

    def test_a_path_outside_the_allowed_roots_is_refused(self) -> None:
        with self.assertRaisesRegex(promotion.PromotionError, "outside"):
            promotion.confined(Path("/etc/passwd"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = promotion.main(["check", "--config", "/etc/hostname"])
        self.assertEqual(code, 1)
        self.assertIn("HOLD: /etc/hostname is outside", out.getvalue())

    def test_paths_in_the_repository_and_temp_are_allowed(self) -> None:
        self.assertEqual(
            promotion.confined(promotion.CONFIG), promotion.CONFIG.resolve()
        )
        with tempfile.TemporaryDirectory() as scratch:
            inside = Path(scratch) / "x.json"
            self.assertEqual(promotion.confined(inside), inside.resolve())

    def test_a_repository_name_cannot_escape_the_receipts(self) -> None:
        for name in ("../x", "a/../b", "a/b/c", "a", "./b", "a/..", "a/.", ".a/b"):
            with self.subTest(name=name), self.assertRaises(promotion.PromotionError):
                promotion.receipt_path(name, Path("receipts"))

    def test_a_dot_led_repository_name_stays_inside_the_receipts(self) -> None:
        receipts = Path("receipts")
        path = promotion.receipt_path("Quantum-L9/.github", receipts)
        self.assertEqual(path, receipts / "Quantum-L9" / ".github.json")
        self.assertEqual(path.parent.parent, receipts)


@unittest.mock.patch.object(counter, "EXIT_DOCS", 10)
@unittest.mock.patch.object(counter, "EXIT_HOURS", 48)
class ModeFlipGateTests(unittest.TestCase):
    """A repository may be ``on`` only with a PROMOTE receipt for it, then."""

    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.receipts = Path(self.scratch.name) / "pr-class-promotions"

    def promote(self, snap: dict | None = None) -> dict[str, Any]:
        snap = snap or snapshot()
        cfg = config()
        verdict = promotion.evaluate(REPO, cfg, snap, NOW, SPEC_TEXT)
        doc = promotion.receipt(verdict, cfg, snap)
        self.write(doc)
        return doc

    def write(self, doc: dict[str, Any]) -> None:
        path = promotion.receipt_path(REPO, self.receipts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc), encoding="utf-8")

    def refusals(self, cfg: dict | None = None) -> list[str]:
        return promotion.check_promotions(
            cfg or config(mode="on"), self.receipts, SPEC_TEXT
        )

    def test_a_flip_without_a_receipt_is_refused(self) -> None:
        refusals = self.refusals()
        self.assertEqual(len(refusals), 1)
        self.assertIn("no promotion receipt", refusals[0])

    def test_a_flip_with_a_promote_receipt_is_accepted(self) -> None:
        self.promote()
        self.assertEqual(self.refusals(), [])

    def test_shadow_and_off_need_no_receipt(self) -> None:
        for mode in ("shadow", "off"):
            with self.subTest(mode=mode):
                self.assertEqual(self.refusals(config(mode=mode)), [])

    def test_a_hold_receipt_is_refused(self) -> None:
        self.promote(snapshot(prs=3))
        refusals = self.refusals()
        self.assertEqual(len(refusals), 1)
        self.assertIn("verdict is 'HOLD'", refusals[0])

    def test_a_forged_promote_verdict_is_refused(self) -> None:
        doc = self.promote(snapshot(prs=3))
        doc["verdict"] = "PROMOTE"
        self.write(doc)
        refusals = self.refusals()
        self.assertEqual(len(refusals), 1)
        self.assertIn("re-evaluates to HOLD", refusals[0])
        self.assertIn("clean_docs_prs", refusals[0])

    def test_tampered_evidence_is_refused(self) -> None:
        doc = self.promote()
        doc["snapshot"]["runs"][0]["verdict"] = "mismatch"
        self.write(doc)
        self.assertIn("digest", self.refusals()[0])

    def test_a_receipt_for_another_repository_is_refused(self) -> None:
        doc = self.promote()
        doc["repository"] = "Quantum-L9/Other"
        self.write(doc)
        self.assertIn("names 'Quantum-L9/Other'", self.refusals()[0])

    def test_an_entry_changed_after_judgement_is_refused(self) -> None:
        self.promote()
        cfg = config(mode="on")
        cfg["repositories"][REPO]["docs_allowlist"].append("src/**")
        self.assertIn("entry changed", self.refusals(cfg)[0])

    def test_a_receipt_judged_on_stale_evidence_is_refused(self) -> None:
        snap = snapshot(scanned_hours_before_now=promotion.FRESH_HOURS + 5)
        doc = self.promote(snap)
        doc["verdict"] = "PROMOTE"
        self.write(doc)
        self.assertIn("evidence_fresh", self.refusals()[0])

    def test_check_cli_exit_codes(self) -> None:
        cfg = Path(self.scratch.name) / "pr-classes.json"
        cfg.write_text(json.dumps(config(mode="on")), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            refused = promotion.main(
                ["check", "--config", str(cfg), "--receipts", str(self.receipts)]
            )
        self.assertEqual(refused, 1)
        self.assertIn("REFUSED:", out.getvalue())
        self.promote()
        with contextlib.redirect_stdout(io.StringIO()):
            accepted = promotion.main(
                ["check", "--config", str(cfg), "--receipts", str(self.receipts)]
            )
        self.assertEqual(accepted, 0)


class CoreConfigurationGateTests(unittest.TestCase):
    """The gate over Core's shipped configuration, on every pull request."""

    def test_every_mode_on_repository_has_a_promote_receipt(self) -> None:
        shipped = json.loads(promotion.CONFIG.read_text(encoding="utf-8"))
        self.assertEqual(promotion.check_promotions(shipped), [])

    def test_the_gate_reads_the_shipped_configuration(self) -> None:
        shipped = json.loads(promotion.CONFIG.read_text(encoding="utf-8"))
        flipped = copy.deepcopy(shipped)
        names = sorted(flipped["repositories"])
        self.assertTrue(names, "Core lists at least one repository")
        for name in names:
            flipped["repositories"][name]["mode"] = "on"
        with tempfile.TemporaryDirectory() as empty:
            refusals = promotion.check_promotions(flipped, Path(empty), SPEC_TEXT)
        self.assertEqual(len(refusals), len(names))


class CiFr01AuditReceiptPathConfinementTests(unittest.TestCase):
    """CI-FR01 audit of #476 (CTO AUDIT M-CI-065, master M-CI-018).

    #476 accepts a dot-led repository name (``Quantum-L9/.github``) as a
    receipt path. These are the negative criteria that relaxation must not
    break: every traversal stays refused, and every name that is accepted
    resolves to a file directly inside ``receipts/<owner>/``.
    Auditor-contributed; do not weaken or skip.
    """

    RECEIPTS = Path("receipts")

    def test_traversal_and_malformed_names_stay_refused(self) -> None:
        refused = (
            # parent and current-directory components
            "..",
            "../x",
            "x/..",
            "a/../b",
            "./b",
            "a/.",
            # an owner made only of dots, and a dot-led owner
            ".../x",
            ".a/b",
            # absolute paths and empty components
            "/etc/passwd",
            "/a/b",
            "a//b",
            "//a",
            # more than owner/name, separators and control characters
            "a/b/c",
            "a\\..\\b",
            "a/b\n..",
            "a/b\n",
            "",
            "a",
        )
        for name in refused:
            with self.subTest(name=name), self.assertRaises(promotion.PromotionError):
                promotion.receipt_path(name, self.RECEIPTS)

    def test_every_accepted_name_stays_inside_its_owner_directory(self) -> None:
        accepted = (
            "Quantum-L9/.github",
            "a/.b",
            "a/..b",
            "a/b..",
            "a/...",
            "a/b.",
            "a/-",
            "Quantum-L9/l9-ci-core",
        )
        root = self.RECEIPTS.resolve()
        for name in accepted:
            with self.subTest(name=name):
                owner = name.split("/", 1)[0]
                path = promotion.receipt_path(name, self.RECEIPTS).resolve()
                self.assertEqual(root / owner, path.parent)
                self.assertTrue(path.name.endswith(".json"))
                self.assertNotIn("/", path.name)


if __name__ == "__main__":
    unittest.main()

"""The nightly findings sink (``tools/nightly_sink.py``, NIGHTLY-SINK).

A fake transport plays GitHub: it records every call and answers from fixed
state, so publishing, the rolling issue and the ratchet are observed end to
end without a network or a credential.
"""

from __future__ import annotations

import base64
import gzip
import io
import json
import subprocess
import os
import sys
import tempfile
import unittest
import zipfile
from urllib.parse import unquote
from collections.abc import Mapping
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import nightly_sink as sink  # noqa: E402
import sink_reuse  # noqa: E402
import target_visibility  # noqa: E402

from tests.tools.test_target_visibility import github as live_visibility  # noqa: E402

REPO = "Quantum-L9/Example"
SHA = "a" * 40
CREATOR = "l9-nightly-dispatch[bot]"


def sarif(*rules: str) -> dict[str, Any]:
    return {
        "version": "2.1.0",
        "runs": [{"tool": {"driver": {"name": "Semgrep"}}, "results": list(rules)}],
    }


def alert(
    number: int,
    category: str = "l9-central/python/",
    rule: str = "r",
    tool: str = "Semgrep",
) -> dict[str, Any]:
    return {
        "number": number,
        "html_url": f"https://github.com/{REPO}/security/code-scanning/{number}",
        "tool": {"name": tool},
        "rule": {"id": rule, "security_severity_level": "high"},
        "most_recent_instance": {
            "category": category,
            "location": {"path": "src/a.py", "start_line": number},
        },
    }


FINGERPRINT = "f" * 64
#: Recorded beside the sink's own steps; never part of its chain (P2 L-G).
SHADOW_STEPS = ("Record the scan key (shadow)", "Keep the scan key (shadow)")


def finding(
    line: int, rule: str = "r", fingerprint: str = FINGERPRINT
) -> dict[str, Any]:
    """A canonical bundle finding that projects onto ``alert(line, rule=rule)``."""
    return {
        "provider_id": "semgrep",
        "provider_rule_id": rule,
        "fingerprint": fingerprint,
        "locations": [{"normalized_path": "src/a.py", "start_line": line}],
    }


def waiver(
    expires: str = "2026-12-31", rule: str = "r", fingerprint: str = FINGERPRINT
) -> dict[str, Any]:
    return {
        "id": "w-1",
        "owner": "@quantum-l9/core",
        "reason": "accepted",
        "created": "2026-11-01",
        "expires": expires,
        "scope": {
            "repository": REPO,
            "provider_id": "semgrep",
            "provider_rule_id": rule,
            "path": "src/a.py",
        },
        "fingerprint": fingerprint,
        "source_sha256": "0" * 64,
    }


def ledger_file(directory: str, *entries: dict[str, Any]) -> Path:
    path = Path(directory) / "finding-waivers.yaml"
    path.write_text(
        json.dumps({"schema": sink.LEDGER_SCHEMA, "waivers": list(entries)})
    )
    return path


def own_if(step: Mapping[str, Any]) -> str:
    """A leg step's condition without the refusal it shares with every other one:
    nothing runs after a refused target (AGENTS.md §111). That each step carries
    the refusal is tests/tools/test_target_visibility.py's."""
    return str(step["if"]).replace(f" && {target_visibility.LEG_PASSED}", "")


class FakeGitHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.alerts: list[dict[str, Any]] = []
        self.issues: list[dict[str, Any]] = []
        self.codeowners: str | None = "* @quantum-l9/core\n"
        self.processing = ["pending", "complete"]
        self.upload_status = 202

    def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        self.calls.append((method, path, body))
        base = f"/repos/{REPO}"
        if method == "POST" and path == f"{base}/code-scanning/sarifs":
            return self.upload_status, {"id": "upload-1"}
        if method == "GET" and path.startswith(f"{base}/code-scanning/sarifs/"):
            return 200, {"processing_status": self.processing.pop(0), "errors": ["bad"]}
        if method == "GET" and path.startswith(f"{base}/code-scanning/alerts"):
            page = int(path.rsplit("page=", 1)[1])
            return 200, self.alerts[(page - 1) * 100 : page * 100]
        if method == "GET" and path.startswith(f"{base}/contents/"):
            if self.codeowners is None or "/.github/CODEOWNERS" not in path:
                return 404, None
            content = base64.b64encode(self.codeowners.encode()).decode()
            return 200, {"content": content}
        if method == "GET" and path.startswith(f"{base}/issues?"):
            return 200, self.issues
        if method == "POST" and path == f"{base}/issues":
            # The rolling issue is the first one opened; the remediation items
            # (tools/remediation_items.py) follow it.
            issue = {
                "number": 7 + len(self.made("POST", "/issues")) - 1,
                "state": "open",
                "body": body["body"],
                "title": body["title"],
            }
            self.issues.append(issue)
            return 201, issue
        if method == "PATCH" and path.startswith(f"{base}/issues/"):
            number = int(path.rsplit("/", 1)[1])
            for issue in self.issues:
                if issue["number"] == number:
                    issue.update(body)
            return 200, {}
        if method == "GET" and path.startswith(f"{base}/labels"):
            return 200, []
        if method == "POST" and path.endswith("/comments"):
            return 201, {}
        return 404, None

    def made(self, method: str, suffix: str) -> list[Any]:
        return [body for m, p, body in self.calls if m == method and p.endswith(suffix)]

    def rolling_opened(self) -> list[Any]:
        """The rolling issue's own creations, apart from remediation items."""
        return [
            body
            for body in self.made("POST", "/issues")
            if sink.ISSUE_MARKER in body["body"]
        ]


class PublishTests(unittest.TestCase):
    def test_every_run_gets_its_instance_category(self) -> None:
        document = sarif()
        document["runs"].append({"tool": {"driver": {"name": "Semgrep"}}})
        out = sink.categorised(document, "python")
        self.assertEqual(
            ["l9-central/python/", "l9-central/python/"],
            [run["automationDetails"]["id"] for run in out["runs"]],
        )
        self.assertNotIn("automationDetails", document["runs"][0], "input untouched")

    def test_invalid_names_and_empty_sarif_are_refused(self) -> None:
        document = sarif()
        with self.assertRaises(sink.SinkError):
            sink.categorised(document, "../x")
        with self.assertRaises(sink.SinkError):
            sink.categorised({"runs": []}, "python")

    def test_upload_is_gzip_base64_and_waits_for_processing(self) -> None:
        github = FakeGitHub()
        result = sink.publish(
            github,
            REPO,
            SHA,
            "refs/heads/main",
            {"python": sarif()},
            sleep=lambda _: None,
        )
        self.assertEqual(
            [{"name": "python", "upload": "upload-1", "status": "complete"}], result
        )
        [body] = github.made("POST", "/code-scanning/sarifs")
        self.assertEqual((SHA, "refs/heads/main"), (body["commit_sha"], body["ref"]))
        sent = json.loads(gzip.decompress(base64.b64decode(body["sarif"])))
        self.assertEqual(
            "l9-central/python/", sent["runs"][0]["automationDetails"]["id"]
        )

    def test_a_refused_rejected_or_unfinished_upload_fails(self) -> None:
        for status, processing in ((403, ["complete"]), (202, ["failed"]), (202, [])):
            with self.subTest(status=status, processing=processing):
                github = FakeGitHub()
                github.upload_status = status
                github.processing = processing or ["pending"] * sink.PROCESSING_POLLS
                files = {"python": sarif()}
                with self.assertRaises(sink.SinkError):
                    sink.publish(
                        github,
                        REPO,
                        SHA,
                        "refs/heads/main",
                        files,
                        sleep=lambda _: None,
                    )

    def test_a_refused_codeql_upload_fails_only_after_the_others_publish(self) -> None:
        """Default setup refuses CodeQL analyses; Semgrep's must still land."""

        class RefusesCodeQL(FakeGitHub):
            def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
                if method == "POST" and path.endswith("/code-scanning/sarifs"):
                    sent = json.loads(gzip.decompress(base64.b64decode(body["sarif"])))
                    category = sent["runs"][0]["automationDetails"]["id"]
                    if category.startswith("l9-central/codeql-"):
                        self.calls.append((method, path, body))
                        return 403, {"message": "default setup is enabled"}
                return super().__call__(method, path, body)

        github = RefusesCodeQL()
        github.processing = ["complete", "complete"]
        files = {"codeql-actions": sarif(), "python": sarif(), "gitleaks": sarif()}
        with self.assertRaises(sink.SinkError) as raised:
            sink.publish(
                github, REPO, SHA, "refs/heads/main", files, sleep=lambda _: None
            )
        self.assertIn("codeql-actions (HTTP 403)", str(raised.exception))
        self.assertIn("default setup", str(raised.exception))
        # All three were attempted; the two that are not CodeQL were accepted.
        self.assertEqual(3, len(github.made("POST", "/code-scanning/sarifs")))
        self.assertEqual(
            2, len([c for c in github.calls if "/code-scanning/sarifs/" in c[1]])
        )

    def test_a_codeql_upload_rejected_in_processing_fails_after_the_others(
        self,
    ) -> None:
        """Default setup accepts the POST (202) and fails processing (48508904847)."""
        github = FakeGitHub()
        # Sorted order: codeql-actions, gitleaks, python.
        github.processing = ["failed", "complete", "complete"]
        files = {"codeql-actions": sarif(), "python": sarif(), "gitleaks": sarif()}
        with self.assertRaises(sink.SinkError) as raised:
            sink.publish(
                github, REPO, SHA, "refs/heads/main", files, sleep=lambda _: None
            )
        self.assertIn("codeql-actions (code scanning rejected", str(raised.exception))
        self.assertIn("default setup", str(raised.exception))
        self.assertEqual(3, len(github.made("POST", "/code-scanning/sarifs")))
        self.assertEqual([], github.processing, "the others were processed")

    def test_any_other_upload_rejected_in_processing_still_fails_at_once(
        self,
    ) -> None:
        github = FakeGitHub()
        github.processing = ["failed", "complete"]
        files = {"gitleaks": sarif(), "python": sarif()}
        with self.assertRaises(sink.UploadRejected):
            sink.publish(
                github, REPO, SHA, "refs/heads/main", files, sleep=lambda _: None
            )
        self.assertEqual(1, len(github.made("POST", "/code-scanning/sarifs")))

    def test_any_other_refused_upload_still_fails_at_once(self) -> None:
        github = FakeGitHub()
        github.upload_status = 403
        with self.assertRaises(sink.SinkError) as raised:
            sink.publish(
                github,
                REPO,
                SHA,
                "refs/heads/main",
                {"codeql-python": sarif(), "python": sarif()},
                sleep=lambda _: None,
            )
        self.assertIn("refused the python upload", str(raised.exception))

    def test_an_empty_retirement_run_never_takes_codeqls_driver(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1, "l9-central/typescript/")]
        codeql = sarif()
        codeql["runs"][0]["tool"]["driver"]["name"] = "CodeQL"
        retire = sink.retired(
            sink.open_alerts(github, REPO),
            {"codeql-actions": codeql, "python": sarif()},
            intended={"python"},
        )
        self.assertEqual(
            "Semgrep", retire["typescript"]["runs"][0]["tool"]["driver"]["name"]
        )


class RetireTests(unittest.TestCase):
    def tonight(self) -> dict[str, Any]:
        document = sarif()
        document["runs"][0]["tool"]["driver"].update(
            {
                "informationUri": "https://example.test",
                "version": "1.2.3",
                "rules": [{"id": "r"}],
            }
        )
        return {"python": document}

    def test_a_category_with_open_alerts_and_no_file_tonight_gets_an_empty_run(
        self,
    ) -> None:
        github = FakeGitHub()
        github.alerts = [
            alert(1),
            alert(2, "l9-central/typescript/"),
            alert(3, "l9-central/consumer-x/"),
        ]
        retire = sink.retired(
            sink.open_alerts(github, REPO), self.tonight(), intended=set(self.tonight())
        )
        self.assertEqual(["consumer-x", "typescript"], sorted(retire))
        self.assertIsNot(retire["typescript"], retire["consumer-x"], "no shared state")
        run = retire["typescript"]["runs"][0]
        self.assertEqual([], run["results"])
        self.assertEqual(
            {
                "name": "Semgrep",
                "informationUri": "https://example.test",
                "version": "1.2.3",
                "rules": [],
            },
            run["tool"]["driver"],
            "the same tool as tonight's analyses, so the category's alerts close",
        )

    def test_a_live_category_without_the_trailing_slash_is_retired(self) -> None:
        """NIGHTLY-RETIRE-FIX: code scanning reads a category back as
        `l9-central/<name>` (no trailing slash). The old filter wanted the
        slash, so on live data it retired nothing."""
        github = FakeGitHub()
        github.alerts = [
            alert(1, "l9-central/python"),  # live shape, published tonight
            alert(2, "l9-central/typescript"),  # live shape, no file tonight
            alert(3, "l9-central/consumer-x/"),  # upload spelling, no file
        ]
        retire = sink.retired(
            sink.open_alerts(github, REPO), self.tonight(), intended=set(self.tonight())
        )
        self.assertEqual(["consumer-x", "typescript"], sorted(retire))
        self.assertNotIn("python", retire, "a live instance is never retired")

    def test_the_old_filter_would_have_retired_nothing_on_live_data(self) -> None:
        live = {2: {"category": "l9-central/typescript", "tool": "Semgrep"}}
        self.assertEqual(
            set(),
            {
                a["category"][len(sink.CATEGORY_PREFIX) : -1]
                for a in live.values()
                if a["category"].endswith("/")
            },
            "the pre-fix expression",
        )
        self.assertEqual(
            ["typescript"],
            sorted(sink.retired(live, self.tonight(), intended={"python"})),
        )

    def test_only_l9_central_categories_are_ever_retired(self) -> None:
        alerts = {
            1: {"category": "/language:python", "tool": "CodeQL"},
            2: {"category": "codeql-python", "tool": "CodeQL"},
            3: {"category": "l9-central/rust", "tool": "Semgrep"},
        }
        self.assertEqual(
            ["rust"], sorted(sink.retired(alerts, self.tonight(), intended={"python"}))
        )

    def test_a_retired_category_keeps_the_tool_that_raised_its_alerts(self) -> None:
        """Codex on #418: code scanning closes alerts only for the same tool and
        category, so a dropped `biome` category must be retired under Biome,
        never under the first file tonight (`actionlint`)."""
        tonight = self.tonight()
        actionlint = sarif()
        actionlint["runs"][0]["tool"]["driver"]["name"] = "actionlint"
        biome = sarif()
        biome["runs"][0]["tool"]["driver"].update({"name": "Biome", "version": "2.0"})
        tonight |= {"actionlint": actionlint}
        github = FakeGitHub()
        github.alerts = [
            alert(1, "l9-central/biome", tool="Biome"),
            alert(2, "l9-central/typescript", tool="Semgrep"),
            alert(3, "l9-central/gitleaks", tool="gitleaks"),
        ]
        retire = sink.retired(
            sink.open_alerts(github, REPO), tonight, intended=set(tonight)
        )
        names = {
            name: document["runs"][0]["tool"]["driver"]["name"]
            for name, document in retire.items()
        }
        self.assertEqual(
            {"biome": "Biome", "typescript": "Semgrep", "gitleaks": "gitleaks"}, names
        )
        self.assertEqual(
            {
                "name": "Semgrep",
                "informationUri": "https://example.test",
                "version": "1.2.3",
                "rules": [],
            },
            retire["typescript"]["runs"][0]["tool"]["driver"],
            "a tool that ran tonight lends its driver details",
        )
        self.assertEqual(
            {"name": "Biome", "rules": []},
            retire["biome"]["runs"][0]["tool"]["driver"],
            "a tool that did not run tonight is named, never borrowed",
        )

    def test_a_category_whose_tool_cannot_be_told_is_left_open(self) -> None:
        alerts = {
            1: {"category": "l9-central/mixed", "tool": "Semgrep"},
            2: {"category": "l9-central/mixed", "tool": "Biome"},
            3: {"category": "l9-central/nameless", "tool": ""},
            4: {"category": "l9-central/rust", "tool": "Semgrep"},
        }
        self.assertEqual(
            ["rust"], sorted(sink.retired(alerts, self.tonight(), intended={"python"}))
        )

    def test_the_alert_record_keeps_its_tool(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1, "l9-central/biome", tool="Biome")]
        self.assertEqual("Biome", sink.open_alerts(github, REPO)[1]["tool"])

    def test_nothing_to_retire_when_every_category_is_published(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1)]
        self.assertEqual(
            {},
            sink.retired(
                sink.open_alerts(github, REPO), self.tonight(), intended={"python"}
            ),
        )

    def test_an_empty_inventory_retires_nothing(self) -> None:
        """An empty inventory names no removal, so it is unknown evidence and
        must be handled exactly like `intended=None` (L9-UNKNOWN-001)."""
        alerts = {
            1: {"category": "l9-central/python", "tool": "Semgrep"},
            2: {"category": "l9-central/bandit", "tool": "bandit"},
            3: {"category": "l9-central/typescript", "tool": "Semgrep"},
        }
        for intended in (None, set()):
            with self.subTest(intended=intended):
                self.assertEqual(
                    {}, sink.retired(alerts, self.tonight(), intended=intended)
                )

    def test_a_non_empty_inventory_retires_only_the_removed_instance(self) -> None:
        """A non-empty inventory naming a removed instance retires only it; an
        intended scanner that produced no SARIF tonight stays open."""
        alerts = {
            1: {"category": "l9-central/python", "tool": "Semgrep"},
            2: {"category": "l9-central/typescript", "tool": "Semgrep"},
            3: {"category": "l9-central/bandit", "tool": "bandit"},
        }
        retire = sink.retired(alerts, self.tonight(), intended={"python", "bandit"})
        self.assertEqual(["typescript"], sorted(retire))
        self.assertNotIn("bandit", retire, "intended but no SARIF tonight")

    def test_an_intended_scanner_without_sarif_tonight_is_not_retired(self) -> None:
        """Negative witnesses: semgrep, bandit, actionlint and biome. An open
        alert in a category whose scanner produced no SARIF tonight is not
        retired while the scanner is named as intended."""
        cases = {
            "semgrep": ("typescript", "Semgrep"),
            "bandit": ("bandit", "bandit"),
            "actionlint": ("actionlint", "actionlint"),
            "biome": ("biome", "Biome"),
        }
        for scanner, (name, tool) in cases.items():
            with self.subTest(scanner=scanner):
                alerts = {1: {"category": f"l9-central/{name}", "tool": tool}}
                self.assertEqual(
                    {},
                    sink.retired(alerts, self.tonight(), intended={name, "python"}),
                    f"{scanner} must not be retired",
                )

    def test_a_failed_skipped_unavailable_or_unknown_run_preserves_findings(
        self,
    ) -> None:
        """A run reported failed, skipped, unavailable or unknown produced no
        SARIF tonight, but that is never removal evidence: an intended
        scanner's alerts stay open."""
        intended = {"python", "typescript", "bandit", "actionlint", "biome"}
        alerts = {
            1: {"category": "l9-central/typescript", "tool": "Semgrep"},
            2: {"category": "l9-central/bandit", "tool": "bandit"},
            3: {"category": "l9-central/actionlint", "tool": "actionlint"},
            4: {"category": "l9-central/biome", "tool": "Biome"},
        }
        self.assertEqual({}, sink.retired(alerts, self.tonight(), intended=intended))


class AlertTests(unittest.TestCase):
    def test_only_l9_central_alerts_count_across_pages(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(n) for n in range(1, 151)] + [alert(500, "codeql/")]
        alerts = sink.open_alerts(github, REPO)
        self.assertEqual(150, len(alerts))
        self.assertNotIn(500, alerts)

    def test_codeowners_star_rule_and_absence(self) -> None:
        github = FakeGitHub()
        github.codeowners = "# owners\n*.py @py\n* @a @b\n/docs/ @docs\n"
        self.assertEqual(["@a", "@b"], sink.codeowners(github, REPO, "refs/heads/main"))
        github.codeowners = None
        self.assertEqual([], sink.codeowners(github, REPO, "refs/heads/main"))


class RatchetTests(unittest.TestCase):
    ALERTS = {1: {}, 2: {}, 3: {}}

    def snapshot(self, *alerts: int) -> dict[str, Any]:
        return {"schema": sink.SNAPSHOT_SCHEMA, "alerts": list(alerts)}

    def test_the_first_night_sets_the_baseline(self) -> None:
        verdict = sink.judge(None, self.ALERTS, {})
        self.assertEqual(
            ("pass", None, []),
            (verdict["ratchet"], verdict["previous_open"], verdict["new"]),
        )

    def test_new_fixed_and_open_against_the_previous_night(self) -> None:
        verdict = sink.judge(self.snapshot(2, 3, 4, 5), self.ALERTS, {})
        self.assertEqual([1], verdict["new"])
        self.assertEqual([4, 5], verdict["fixed"])
        self.assertEqual("pass", verdict["ratchet"])

    def test_a_rise_fails_unless_ledger_waived_findings_cover_it(self) -> None:
        previous = self.snapshot(1, 2)
        self.assertEqual("fail", sink.judge(previous, self.ALERTS, {})["ratchet"])
        verdict = sink.judge(previous, self.ALERTS, {3: "w-1"})
        self.assertEqual(
            ("pass", [1, 2], {3: "w-1"}),
            (verdict["ratchet"], verdict["open"], verdict["waived"]),
        )

    def test_an_advisory_category_is_listed_and_never_counted(self) -> None:
        """Biome is advisory nightly: its first night, or a rise, never fails."""

        def alert(category: str) -> dict[str, str]:
            return {
                "category": category,
                "rule": "r",
                "severity": "error",
                "path": "a.js",
                "line": "1",
                "url": "https://example.invalid/1",
            }

        alerts = {
            1: alert("l9-central/python/"),
            2: alert("l9-central/biome/"),
            3: alert("l9-central/biome/"),
        }
        advisory = sink.advisory_alerts(alerts)
        self.assertEqual({2, 3}, advisory)
        verdict = sink.judge(self.snapshot(1), alerts, {}, advisory)
        self.assertEqual(
            ("pass", [1], [2, 3], [], 1),
            (
                verdict["ratchet"],
                verdict["open"],
                verdict["advisory"],
                verdict["new"],
                len(verdict["accepted"]),
            ),
        )
        rendered = sink.render(
            "Quantum-L9/x", "a" * 40, [], alerts, verdict, "2026-11-22", ""
        )
        self.assertIn("- Advisory tools (reported, never counted): 2", rendered)
        self.assertIn("### Advisory (not counted)", rendered)


class LedgerTests(unittest.TestCase):
    TODAY = date(2026, 11, 21)

    def test_live_entries_for_this_repository_only(self) -> None:
        other = waiver()
        other["id"] = "w-2"
        other["scope"] = {**other["scope"], "repository": "Quantum-L9/Other"}
        with tempfile.TemporaryDirectory() as tmp:
            path = ledger_file(tmp, waiver(), other)
            self.assertEqual(
                ["w-1"], [e["id"] for e in sink.load_ledger(path, REPO, self.TODAY)]
            )

    def test_an_expired_entry_stops_excluding_its_finding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = ledger_file(tmp, waiver(expires="2026-11-20"))
            self.assertEqual([], sink.load_ledger(path, REPO, self.TODAY))
            path = ledger_file(tmp, waiver(expires="2026-11-21"))
            self.assertEqual(
                1,
                len(sink.load_ledger(path, REPO, self.TODAY)),
                "in force on its expiry day",
            )

    def test_a_malformed_or_missing_ledger_fails_closed(self) -> None:
        broken = waiver()
        del broken["source_sha256"]
        with tempfile.TemporaryDirectory() as tmp:
            for path in (
                ledger_file(tmp, broken),
                Path(tmp) / "absent.yaml",
            ):
                with self.subTest(path=path.name), self.assertRaises(sink.SinkError):
                    sink.load_ledger(path, REPO, self.TODAY)
            bad = Path(tmp) / "bad.yaml"
            bad.write_text(
                json.dumps({"schema": "l9.nightly-ratchet-waivers/v1", "waivers": []})
            )
            with self.assertRaises(sink.SinkError):
                sink.load_ledger(bad, REPO, self.TODAY)

    def test_the_committed_central_ledger_loads(self) -> None:
        path = ROOT / ".github/actions/resolve-governance/finding-waivers.yaml"
        self.assertIsInstance(sink.load_ledger(path, REPO, self.TODAY), list)

    def test_waived_findings_match_rule_path_and_fingerprint(self) -> None:
        bundles = {
            "python": {
                "findings": [
                    finding(2),
                    finding(3, rule="other"),
                    finding(4, fingerprint="e" * 64),
                ]
            }
        }
        self.assertEqual(
            {("l9-central/python/", "r", "src/a.py", "2"): "w-1"},
            sink.waived_findings(bundles, [waiver()]),
        )

    def test_the_alert_key_uses_the_canonical_rule_id_like_the_sarif(self) -> None:
        canonical = {**finding(2), "canonical_rule_id": "l9.canonical"}
        keys = sink.waived_findings({"python": {"findings": [canonical]}}, [waiver()])
        self.assertEqual(
            {("l9-central/python/", "l9.canonical", "src/a.py", "2")}, set(keys)
        )


class ReportTests(unittest.TestCase):
    def run_report(
        self,
        github: FakeGitHub,
        ledger: list[dict[str, Any]] | None = None,
        bundles: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return sink.report(
            github,
            REPO,
            SHA,
            "refs/heads/main",
            CREATOR,
            ledger or [],
            bundles or {},
            "2026-11-21",
            "https://github.com/Quantum-L9/l9-ci-core/actions/runs/1",
        )

    def items(self, github: FakeGitHub) -> dict[str, str]:
        """Remediation items by title, with their state."""
        return {
            issue["title"]: issue["state"]
            for issue in github.issues
            if "l9-remediation-item/v1" in issue["body"]
        }

    def test_counted_findings_get_one_remediation_item_per_rule(self) -> None:
        github = FakeGitHub()
        github.alerts = [
            alert(1, rule="a"),
            alert(2, rule="a"),
            alert(3, rule="b"),
            # Biome is advisory: listed in the rolling issue, never an item.
            alert(4, category="l9-central/biome/", rule="lint", tool="Biome"),
        ]
        result = self.run_report(github)
        self.assertEqual(2, result["remediation_items"]["opened"])
        self.assertEqual(
            {
                "Security finding: a (Semgrep)": "open",
                "Security finding: b (Semgrep)": "open",
            },
            self.items(github),
        )
        self.assertEqual(
            1, len(github.rolling_opened()), "the rolling issue is unchanged"
        )

    def test_a_rule_with_no_finding_left_closes_its_item_and_the_rest_stay(
        self,
    ) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1, rule="a"), alert(3, rule="b")]
        self.run_report(github)
        github.alerts = [alert(1, rule="a")]
        result = self.run_report(github)
        self.assertEqual(
            (1, 1),
            (
                result["remediation_items"]["closed"],
                result["remediation_items"]["unchanged"],
            ),
        )
        self.assertEqual(
            {
                "Security finding: a (Semgrep)": "open",
                "Security finding: b (Semgrep)": "closed",
            },
            self.items(github),
        )
        [comment] = github.made("POST", "/comments")
        self.assertIn("no counted occurrence left", comment["body"])

    def test_a_night_opens_a_bounded_number_of_items(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(n, rule=f"rule-{n}") for n in range(1, 9)]
        result = self.run_report(github)["remediation_items"]
        self.assertEqual(
            (sink.SECURITY_ITEMS_PER_NIGHT, 8 - sink.SECURITY_ITEMS_PER_NIGHT),
            (result["opened"], result["deferred"]),
        )

    def test_a_refused_item_fails_the_report(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1)]
        original = sink.remediation_items.reconcile

        def refuse(*args: Any, **kwargs: Any) -> Any:
            raise sink.remediation_items.ItemError("HTTP 403")

        sink.remediation_items.reconcile = refuse
        self.addCleanup(setattr, sink.remediation_items, "reconcile", original)
        with self.assertRaisesRegex(sink.SinkError, "remediation items"):
            self.run_report(github)

    def test_the_first_night_opens_one_issue_with_owner_and_snapshot(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1), alert(2)]
        result = self.run_report(github)
        self.assertEqual((7, "pass"), (result["issue"], result["ratchet"]))
        [created] = github.rolling_opened()
        self.assertEqual(sink.ISSUE_TITLE, created["title"])
        self.assertIn("@quantum-l9/core", created["body"])
        self.assertIn("first night sets the baseline", created["body"])
        self.assertEqual([1, 2], sink.snapshot_of(created["body"])["alerts"])
        self.assertIn(
            f"https://github.com/{REPO}/security/code-scanning/1", created["body"]
        )

    def test_the_next_night_updates_the_same_issue_in_place(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1), alert(2)]
        self.run_report(github)
        github.alerts = [alert(2)]
        result = self.run_report(github)
        self.assertEqual(1, len(github.rolling_opened()), "never one per night")
        self.assertEqual(1, len(github.made("PATCH", "/issues/7")))
        self.assertEqual(
            ([], [1], "pass"), (result["new"], result["fixed"], result["ratchet"])
        )
        self.assertEqual([], github.made("POST", "/comments"))

    def test_an_unwaived_rise_is_recorded_on_the_issue_and_fails(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1)]
        self.run_report(github)
        github.alerts = [alert(1), alert(2)]
        result = self.run_report(github)
        self.assertEqual("fail", result["ratchet"])
        [comment] = github.made("POST", "/comments")
        self.assertIn("rose from 1 to 2", comment["body"])
        self.assertIn("central finding-waiver ledger", comment["body"])

    def test_a_failed_ratchet_keeps_the_last_accepted_snapshot(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1)]
        self.run_report(github)
        github.alerts = [alert(1), alert(2)]
        self.assertEqual("fail", self.run_report(github)["ratchet"])
        self.assertEqual([1], sink.snapshot_of(github.issues[0]["body"])["alerts"])
        again = self.run_report(github)
        self.assertEqual(
            ("fail", 1),
            (again["ratchet"], again["previous_open"]),
            "a re-run cannot clear a rise",
        )
        github.alerts = [alert(1)]
        self.assertEqual("pass", self.run_report(github)["ratchet"])

    def test_a_ledger_waived_finding_is_listed_and_not_counted(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1)]
        self.run_report(github)
        github.alerts = [alert(1), alert(2)]
        bundles = {"python": {"findings": [finding(2)]}}
        result = self.run_report(github, [waiver()], bundles)
        self.assertEqual(
            ("pass", [1], {2: "w-1"}),
            (result["ratchet"], result["open"], result["waived"]),
        )
        self.assertEqual([], github.made("POST", "/comments"))
        body = github.issues[0]["body"]
        self.assertIn("waiver `w-1`", body)
        self.assertEqual([1], sink.snapshot_of(body)["alerts"])

    def test_another_authors_issue_or_a_pull_request_is_not_the_rolling_issue(
        self,
    ) -> None:
        github = FakeGitHub()
        github.issues = [
            {"number": 3, "body": "unrelated"},
            {"number": 4, "body": sink.ISSUE_MARKER, "pull_request": {}},
        ]
        github.alerts = [alert(1)]
        self.assertEqual(7, self.run_report(github)["issue"])


PIP_AUDIT_REPORT = {
    "dependencies": [
        {
            "name": "Jinja2",
            "version": "3.1.4",
            "vulns": [
                {
                    "id": "GHSA-q2x7-8rv6-6q7h",
                    "fix_versions": ["3.1.5"],
                    "aliases": ["CVE-2024-56201"],
                    "description": "d",
                }
            ],
        },
        {"name": "anyio", "version": "4.6.2", "vulns": []},
        {
            "name": "urllib3",
            "version": "2.2.1",
            "vulns": [
                {
                    "id": "PYSEC-2024-1",
                    "fix_versions": [],
                    "aliases": [],
                    "description": "d",
                }
            ],
        },
    ],
    "fixes": [],
}


class DependencyAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "uv.lock").write_text("x\n")
        self.report = self.dir / "audit.json"
        self.report.write_text(json.dumps(PIP_AUDIT_REPORT))

    def audit(
        self,
        python: str = "true",
        outcome: str = "executed_fail",
        packages: str = "119",
    ) -> dict[str, Any]:
        return sink.dependency_audit(python, outcome, packages, self.report, self.dir)

    def test_an_executed_audit_counts_packages_and_known_vulnerabilities(self) -> None:
        audit = self.audit()
        self.assertEqual(
            ("executed", 119, "uv.lock"),
            (audit["status"], audit["packages"], audit["lock"]),
        )
        self.assertEqual(
            ["jinja2==3.1.4 GHSA-q2x7-8rv6-6q7h", "urllib3==2.2.1 PYSEC-2024-1"],
            sorted(audit["vulns"]),
        )

    def test_no_python_project_is_not_applicable(self) -> None:
        self.assertEqual("not_applicable", self.audit(python="false")["status"])

    def test_an_audit_that_did_not_conclude_is_incomplete(self) -> None:
        for outcome, packages in (
            ("", "119"),
            ("not_executed (no lock file)", ""),
            ("executed_pass", ""),
        ):
            with self.subTest(outcome=outcome):
                self.assertEqual(
                    "incomplete",
                    self.audit(outcome=outcome, packages=packages)["status"],
                )
        self.report.unlink()
        self.assertEqual("incomplete", self.audit()["status"], "no JSON report")
        self.report.write_text(json.dumps({"dependencies": []}))
        self.assertEqual(
            "incomplete", self.audit()["status"], "a failure with nothing reported"
        )

    def test_the_requirements_file_is_the_lock_without_uv_lock(self) -> None:
        (self.dir / "uv.lock").unlink()
        self.assertEqual("requirements.txt", self.audit()["lock"])

    def test_the_central_ledger_waives_a_known_vulnerability(self) -> None:
        audit = self.audit()
        entry = waiver()
        entry["scope"] = {
            "repository": REPO,
            "provider_id": "pip-audit",
            "provider_rule_id": "PYSEC-2024-1",
            "path": "uv.lock",
        }
        entry["fingerprint"] = sink.dependency_fingerprint(
            "urllib3", "2.2.1", "PYSEC-2024-1"
        )
        self.assertEqual(
            {"urllib3==2.2.1 PYSEC-2024-1": "w-1"},
            sink.waived_dependencies(audit, [entry]),
        )
        entry["scope"] = {**entry["scope"], "path": "requirements.txt"}
        self.assertEqual(
            {}, sink.waived_dependencies(audit, [entry]), "the path must match"
        )
        self.assertEqual(
            {},
            sink.waived_dependencies(audit, [waiver()]),
            "a Semgrep entry waives nothing here",
        )

    def test_the_first_night_is_the_baseline_and_a_rise_fails(self) -> None:
        audit = self.audit()
        first = sink.judge_dependencies(None, audit, {})
        self.assertEqual(
            ("pass", None, 2),
            (first["ratchet"], first["previous_open"], len(first["open"])),
        )
        previous = {"dependencies": ["urllib3==2.2.1 PYSEC-2024-1"]}
        rose = sink.judge_dependencies(previous, audit, {})
        self.assertEqual(
            ("fail", ["urllib3==2.2.1 PYSEC-2024-1"]),
            (rose["ratchet"], rose["accepted"]),
        )
        waived = sink.judge_dependencies(
            previous, audit, {"jinja2==3.1.4 GHSA-q2x7-8rv6-6q7h": "w-1"}
        )
        self.assertEqual("pass", waived["ratchet"])

    def test_an_incomplete_audit_fails_and_keeps_the_bar(self) -> None:
        previous = {"dependencies": ["a==1 X"]}
        verdict = sink.judge_dependencies(previous, self.audit(outcome=""), {})
        self.assertEqual(
            ("fail", ["a==1 X"]), (verdict["ratchet"], verdict["accepted"])
        )

    def test_the_issue_has_a_pip_audit_section_and_per_tool_counts(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1)]
        audit = self.audit()
        result = sink.report(
            github,
            REPO,
            SHA,
            "refs/heads/main",
            CREATOR,
            [],
            {},
            "2026-11-21",
            "",
            audit,
        )
        self.assertEqual("pass", result["ratchet"])
        body = github.issues[0]["body"]
        self.assertIn("- Semgrep, open in code scanning: **1**", body)
        self.assertIn(
            "- pip-audit, known vulnerabilities: **2** in 119 audited packages", body
        )
        self.assertIn("## pip-audit (full resolved lock)", body)
        self.assertIn("- Packages audited: 119 from `uv.lock`", body)
        self.assertIn(
            "[GHSA-q2x7-8rv6-6q7h](https://osv.dev/vulnerability/GHSA-q2x7-8rv6-6q7h)",
            body,
        )
        self.assertEqual(sorted(audit["vulns"]), sink.snapshot_of(body)["dependencies"])

    def test_a_vulnerability_rise_fails_the_night_and_is_recorded(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1)]
        only = dict(PIP_AUDIT_REPORT)
        only["dependencies"] = PIP_AUDIT_REPORT["dependencies"][2:]
        self.report.write_text(json.dumps(only))
        sink.report(
            github,
            REPO,
            SHA,
            "refs/heads/main",
            CREATOR,
            [],
            {},
            "2026-11-20",
            "",
            self.audit(),
        )
        self.report.write_text(json.dumps(PIP_AUDIT_REPORT))
        result = sink.report(
            github,
            REPO,
            SHA,
            "refs/heads/main",
            CREATOR,
            [],
            {},
            "2026-11-21",
            "",
            self.audit(),
        )
        self.assertEqual(
            ("fail", False), (result["ratchet"], result["rose"]), "Semgrep did not rise"
        )
        [comment] = github.made("POST", "/comments")
        self.assertIn(
            "known vulnerabilities (pip-audit) rose from 1 to 2", comment["body"]
        )
        self.assertEqual(1, len(github.rolling_opened()), "still one rolling issue")


class OwnNightTests(unittest.TestCase):
    """A repository that runs the sink on itself (AGENTS.md section 113) writes with
    its own token, and goes on with the issue Core's App opened: the ratchet's
    state is in that issue."""

    OWN = "github-actions[bot]"

    class GitHub(FakeGitHub):
        """GitHub's ``creator`` filter, and who opened each issue."""

        writer = CREATOR

        def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
            status, answer = super().__call__(method, path, body)
            if method == "POST" and path.endswith("/issues"):
                answer["by"] = self.writer
            if method == "GET" and "/issues?" in path:
                creator = unquote(path.split("creator=")[1].split("&")[0])
                answer = [i for i in answer if i["by"] == creator]
            return status, answer

    def night(self, github: FakeGitHub, *, own: bool) -> dict[str, Any]:
        return sink.report(
            github,
            REPO,
            SHA,
            "refs/heads/main",
            self.OWN if own else CREATOR,
            [],
            {},
            "2026-12-31",
            "",
            inherited=CREATOR if own else "",
        )

    def test_the_apps_issue_and_its_baseline_are_continued(self) -> None:
        github = self.GitHub()
        github.alerts = [alert(1)]
        self.assertEqual("pass", self.night(github, own=False)["ratchet"])
        github.writer = self.OWN
        kept = self.night(github, own=True)
        self.assertEqual((7, "pass"), (kept["issue"], kept["ratchet"]))
        self.assertEqual(1, len(github.rolling_opened()), "no second rolling issue")
        # The remediation item the App opened is the same item, not a second one.
        self.assertEqual(
            (0, 0),
            (
                kept["remediation_items"]["opened"],
                kept["remediation_items"]["closed"],
            ),
        )
        # A rise is judged against the App's last night, not taken as a first night.
        github.alerts = [alert(1), alert(2)]
        self.assertEqual("fail", self.night(github, own=True)["ratchet"])

    def test_the_apps_remediation_item_is_closed_by_the_own_night(self) -> None:
        github = self.GitHub()
        github.alerts = [alert(1)]
        self.assertEqual(
            1, self.night(github, own=False)["remediation_items"]["opened"]
        )
        github.writer, github.alerts = self.OWN, []
        self.assertEqual(1, self.night(github, own=True)["remediation_items"]["closed"])

    def test_a_token_without_the_write_permission_fails_the_night_by_name(self) -> None:
        def refused(method: str, path: str, body: Any) -> tuple[int, Any]:
            if method == "GET":
                return FakeGitHub()(method, path, body)
            return 403, {"message": "Resource not accessible by integration"}

        with self.assertRaisesRegex(
            sink.SinkError, "HTTP 403.*Resource not accessible by integration"
        ):
            self.night(refused, own=True)  # type: ignore[arg-type]

    def test_a_project_below_the_root_is_audited_where_it_is(self) -> None:
        import yaml  # noqa: PLC0415

        text = (ROOT / sink.WORKFLOW).read_text(encoding="utf-8")
        steps = {s.get("id"): s for s in yaml.safe_load(text)["jobs"]["sink"]["steps"]}
        for name in ("detect", "pip_audit"):
            self.assertEqual(
                "${{ inputs.project-dir || '.' }}", steps[name]["working-directory"]
            )
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp, "service")
            project.mkdir()
            (project / "pyproject.toml").touch()
            for directory, found in ((Path(tmp), "false"), (project, "true")):
                output = Path(tmp, "out")
                output.write_text("")
                env = {
                    "PATH": os.environ["PATH"],
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_STEP_SUMMARY": os.devnull,
                }
                subprocess.run(
                    ["bash", "-c", steps["detect"]["run"]],
                    cwd=directory,
                    env=env,
                    check=True,
                    capture_output=True,
                )
                self.assertIn(f"python={found}\n", output.read_text())


class CommandLineTests(unittest.TestCase):
    def test_exit_codes(self) -> None:
        args = [
            "report",
            "--repository",
            REPO,
            "--commit",
            SHA,
            "--creator",
            CREATOR,
            "--ledger",
            "/nonexistent.yaml",
            "--bundle-dir",
            "/nonexistent",
            "--python-project",
            "false",
            "--pip-audit-outcome",
            "",
            "--pip-audit-packages",
            "",
            "--pip-audit-report",
            "/nonexistent.json",
            "--lock-dir",
            "/nonexistent",
        ]
        with (
            mock.patch.dict("os.environ", {}, clear=True),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(2, sink.main(args), "no token: cannot conclude")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(
                2,
                sink.main(
                    [
                        "report",
                        "--repository",
                        "bad",
                        "--commit",
                        SHA,
                        "--creator",
                        CREATOR,
                        "--ledger",
                        "x",
                        "--bundle-dir",
                        "y",
                        "--python-project",
                        "false",
                        "--pip-audit-outcome",
                        "",
                        "--pip-audit-packages",
                        "",
                        "--pip-audit-report",
                        "/nonexistent.json",
                        "--lock-dir",
                        "/nonexistent",
                    ]
                ),
            )
        github = FakeGitHub()
        github.alerts = [alert(1)]
        github.issues = [
            {
                "number": 7,
                "body": sink.render(
                    REPO, SHA, [], {}, sink.judge(None, {}, {}), "2026-11-20", ""
                ),
            }
        ]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bundle_dir = Path(tmp.name, "bundles")
        bundle_dir.mkdir()
        (bundle_dir / "python.json").write_text(json.dumps({"findings": []}))
        args[args.index("--ledger") + 1] = str(ledger_file(tmp.name))
        args[args.index("--bundle-dir") + 1] = str(bundle_dir)
        # The report reads the scanned checkout's tracked files (CICV-M108).
        args[args.index("--lock-dir") + 1] = str(git_checkout(Path(tmp.name, "repo")))
        with (
            mock.patch.dict("os.environ", {sink.TOKEN_ENV: "t"}),
            mock.patch.object(
                sink.nightly_apply, "http_transport", return_value=github
            ),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                1, sink.main(args), "a rise from 0 to 1 with no waiver fails"
            )


class WorkflowTests(unittest.TestCase):
    """nightly-sink.yml is central-semgrep.yml's scan steps, then the sink."""

    scan = (ROOT / sink.SCAN).read_text(encoding="utf-8")
    org_ci = (ROOT / sink.ORG_CI).read_text(encoding="utf-8")
    committed = (ROOT / sink.WORKFLOW).read_text(encoding="utf-8")

    def test_committed_workflow_is_current(self) -> None:
        self.assertEqual(self.committed, sink.render_workflow(self.scan, self.org_ci))

    def sink_job_steps(self) -> list[dict[str, Any]]:
        """The leg's steps, each with its own condition only (:func:`own_if`)."""
        import yaml  # noqa: PLC0415

        steps = yaml.safe_load(self.committed)["jobs"]["sink"]["steps"]
        return [{**s, "if": own_if(s)} if "if" in s else s for s in steps]

    def test_the_dependency_audit_is_the_pip_audit_checks_own_step(self) -> None:
        """Reused, not copied: the nightly runs the `pip-audit` check's script."""
        import yaml  # noqa: PLC0415

        # P0 C.3: org-ci guards each scanner step with `!cancelled()`; the
        # night runs the check as its own section, so it compares unguarded.
        security = yaml.safe_load(sink.unguard(self.org_ci))["jobs"]["scanners"][
            "steps"
        ]
        steps = self.sink_job_steps()
        for name in sink.AUDIT_STEPS:
            [original] = [s for s in security if s.get("name") == name]
            [inlined] = [s for s in steps if s.get("name") == name]
            self.assertEqual(original.get("run"), inlined.get("run"), name)
            self.assertEqual(original.get("uses"), inlined.get("uses"), name)
            self.assertEqual(original.get("if"), inlined.get("if"), name)

    def test_the_nightly_audits_the_full_lock_with_a_json_report(self) -> None:
        [audit] = [s for s in self.sink_job_steps() if s.get("id") == "pip_audit"]
        env = audit["env"]
        self.assertEqual("nightly", env["EVENT_NAME"], "not a PR/merge/push: full lock")
        self.assertEqual(sink.AUDIT_REPORT, env["PIP_AUDIT_REPORT"])
        self.assertNotIn("L9_CI_INSTALL_COMMAND", env)
        self.assertNotIn("L9_CI_INSTALL_COMMAND", audit["run"])
        self.assertEqual("${{ matrix.revision }}", env["EVENT_SHA"])
        self.assertNotIn("continue-on-error", audit, "fail-closed: never fail-open")
        # CORE-432: the evidence roots key on the audited (matrix) repository.
        self.assertEqual("${{ matrix.repository }}", env["REPOSITORY"])
        self.assertEqual(
            "Quantum-L9/l9-semantic-compiler-engine=tests/specimens",
            env["PIP_AUDIT_EVIDENCE_ROOTS"],
        )
        steps = self.sink_job_steps()
        names = [s.get("name") or s.get("id") for s in steps]
        self.assertLess(
            names.index("Python dependency audit (pip-audit)"),
            names.index("Mint the sink token for this repository (GitHub App)"),
            "the audit and its counts do not wait on the token",
        )
        [summary] = [
            s for s in steps if s.get("name") == "Summarize the dependency audit"
        ]
        self.assertEqual(
            "${{ steps.pip_audit.outputs.packages }}", summary["env"]["PACKAGES"]
        )

    def test_each_sink_step_waits_on_the_one_before_it(self) -> None:
        """A failed audit still reaches the issue; a failed upload never does."""
        steps = self.sink_job_steps()
        names = [s.get("name") for s in steps]
        start = names.index("Fetch the sink tool (Core, this run's revision)")
        self.assertEqual(
            [
                "${{ !cancelled() && steps.project_sarif.outcome == 'success'"
                " && steps.biome_check.outcome != 'failure'"
                " && steps.gitleaks.outcome != 'failure'"
                " && steps.no_bytecode.outcome != 'failure'"
                " && steps.sha_pins.outcome != 'failure'"
                " && steps.codeql_analyze.outcome != 'failure'"
                " && steps.actionlint_check.outcome != 'failure'"
                " && steps.bandit.outcome != 'failure' }}",
                # The App token is minted in Core's run only; without it the steps
                # below still wait for the tool (AGENTS.md section 113).
                "${{ !cancelled() && github.repository == 'Quantum-L9/l9-ci-core'"
                " && steps.sink_tool.outcome == 'success' }}",
                "${{ !cancelled() && steps.sink_tool.outcome == 'success'"
                " && (steps.sink_token.outcome == 'success'"
                " || github.repository != 'Quantum-L9/l9-ci-core') }}",
                "${{ !cancelled() && steps.upload_sarif.outcome == 'success' }}",
            ],
            [s.get("if") for s in steps[start:] if s.get("name") not in SHADOW_STEPS],
        )
        self.assertNotIn("pip_audit", " ".join(str(s.get("if")) for s in steps[start:]))

    def test_the_scan_key_shadow_cannot_change_the_night(self) -> None:
        steps = self.sink_job_steps()
        shadow = [s for s in steps if s.get("name") in SHADOW_STEPS]
        self.assertEqual(list(SHADOW_STEPS), [s["name"] for s in shadow])
        record, keep = shadow
        self.assertIn("|| echo", record["run"])
        self.assertNotIn("::error", record["run"])
        self.assertEqual("ignore", keep["with"]["if-no-files-found"])
        for step in steps:
            if step is not keep:
                self.assertNotIn("scan_key", json.dumps(step.get("if")))
        # The comparison looks a key up by the name it was uploaded under.
        name = sink_reuse.artifact_name("REVISION", 7, "SLUG")
        for value, expression in (
            ("REVISION", "matrix.revision"),
            ("7", "github.run_attempt"),
            ("SLUG", "matrix.slug"),
        ):
            name = name.replace(value, "${{ " + expression + " }}")
        self.assertEqual(name, keep["with"]["name"])
        # The recorder holds the run's own read token, never the sink's.
        self.assertEqual("${{ github.token }}", record["env"]["GH_TOKEN"])
        self.assertNotIn("secrets.", json.dumps(record))

    def test_the_report_step_receives_the_audit(self) -> None:
        [step] = [
            s
            for s in self.sink_job_steps()
            if s.get("name")
            == "Update the nightly findings issue and apply the ratchet"
        ]
        self.assertEqual(
            "${{ steps.pip_audit.outputs.outcome }}", step["env"]["PIP_AUDIT_OUTCOME"]
        )
        self.assertEqual(
            "${{ steps.detect.outputs.python }}", step["env"]["PYTHON_PROJECT"]
        )
        for flag in ("--pip-audit-report", "--pip-audit-outcome", "--lock-dir"):
            self.assertIn(flag, step["run"])

    def test_a_missing_security_step_is_refused(self) -> None:
        moved = self.org_ci.replace(
            "name: Python dependency audit (pip-audit)", "name: Audit"
        )
        with self.assertRaises(sink.SinkError):
            sink.audit_steps(sink.pip_audit_workflow(moved))

    def test_a_missing_pip_audit_job_is_refused(self) -> None:
        with self.assertRaises(sink.SinkError):
            sink.pip_audit_workflow(
                self.org_ci.replace(
                    "# --- scanner: pip-audit ---", "# --- scanner: audit ---"
                )
            )

    def test_scan_is_a_nightly_whole_tree_run_under_its_own_matrix_id(self) -> None:
        steps = sink.sink_steps(self.scan)
        self.assertIn("          INPUT_EVENT: nightly\n", steps)
        self.assertIn("          INPUT_MATRIX_ID: nightly-${{ matrix.slug }}\n", steps)
        self.assertNotIn("inputs.event", steps)
        self.assertNotIn("canary-", steps)

    def test_the_scans_own_enforcement_is_not_run(self) -> None:
        """The sink judges the findings (the ratchet), not the scan's gate."""
        steps = sink.sink_steps(self.scan)
        self.assertNotIn("Enforce central mode on SDK technical gate", steps)
        self.assertIn("Enforce central mode on SDK technical gate", self.scan)
        self.assertNotIn("needs.", steps)
        self.assertIn("name: Project SARIF (SDK-owned)", steps)

    def test_sink_token_is_minted_per_repository_with_least_permissions(self) -> None:
        import yaml  # noqa: PLC0415

        workflow = yaml.safe_load(self.committed)
        self.assertEqual({"contents": "read"}, workflow["permissions"])
        job = workflow["jobs"]["sink"]
        # The two writes are a repository's own night's (AGENTS.md section 113):
        # what publishes in Core's run is the App token below, never github.token.
        self.assertEqual(
            {
                "contents": "read",
                "actions": "read",
                "security-events": "write",
                "issues": "write",
            },
            job["permissions"],
        )
        mint = next(s for s in job["steps"] if s.get("id") == "sink_token")
        self.assertEqual(
            {
                "permission-security-events": "write",
                "permission-issues": "write",
                "permission-contents": "read",
            },
            {k: v for k, v in mint["with"].items() if k.startswith("permission-")},
        )
        self.assertEqual("${{ matrix.name }}", mint["with"]["repositories"])
        import re  # noqa: PLC0415

        self.assertEqual(
            {"L9_GITHUB_READ_TOKEN", "L9_NIGHTLY_APP_PRIVATE_KEY"},
            set(re.findall(r"secrets\.([A-Z0-9_]+)", self.committed)),
        )
        self.assertEqual(
            "github.repository_owner == 'Quantum-L9'",
            workflow["jobs"]["plan"]["if"],
        )

    def test_the_sink_runs_the_semgrep_scan_on_a_clean_checkout_only(self) -> None:
        """No repository verification, Biome, scan tree or baseline: the
        pull-request gate's own steps are not the sink's (docs/semgrep-runs-nightly.md)."""
        steps = sink.sink_steps(self.scan)
        for absent in (
            "id: repository_verify",
            "id: biome_check",
            "id: scan_tree",
            "id: baseline",
            "baseline-commit",
        ):
            self.assertNotIn(absent, steps)
        for present in ("id: instances", "id: aggregate", "operation: semgrep-run"):
            self.assertIn(present, steps)

    def test_biome_runs_nightly_on_the_whole_tree_advisory(self) -> None:
        """The org-ci `Biome` check's own steps, after its checkout: a schedule
        has no base, so the scope is the whole tree; findings go to code
        scanning instead of failing the night (operator, 2026-11-21)."""
        steps = self.sink_job_steps()
        [scope] = [s for s in steps if s.get("id") == "biome_scope"]
        [run] = [s for s in steps if s.get("id") == "biome_check"]
        self.assertEqual("", scope["env"]["PR_BASE"])
        self.assertEqual("", scope["env"]["PUSH_BEFORE"])
        self.assertEqual("advisory", run["env"]["L9_BIOME_MODE"])
        self.assertEqual("Run Biome check (advisory in the nightly sink)", run["name"])
        names = [s.get("name") for s in steps]
        self.assertEqual(1, names.count("Checkout immutable event revision"))
        self.assertLess(
            names.index("Run Biome check (advisory in the nightly sink)"),
            names.index("Project Biome's SARIF for code scanning"),
        )
        self.assertLess(
            names.index("Project Biome's SARIF for code scanning"),
            names.index("Upload SARIF to code scanning"),
        )

    def test_biome_sarif_is_projected_with_repository_relative_uris(self) -> None:
        [project] = [
            s
            for s in self.sink_job_steps()
            if s.get("name") == "Project Biome's SARIF for code scanning"
        ]
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp, "work")
            (workspace / "src").mkdir(parents=True)
            runner = Path(tmp, "runner")
            runner.mkdir()
            sarif = {
                "runs": [
                    {
                        "results": [
                            {
                                "locations": [
                                    {
                                        "physicalLocation": {
                                            "artifactLocation": {
                                                "uri": str(workspace / "src" / "a.js")
                                            }
                                        }
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }
            (runner / "biome.sarif").write_text(json.dumps(sarif), encoding="utf-8")
            subprocess.run(
                ["bash", "-c", project["run"]],
                cwd=workspace,
                env={
                    "PATH": os.environ["PATH"],
                    "RUNNER_TEMP": str(runner),
                    "GITHUB_WORKSPACE": str(workspace),
                },
                check=True,
                capture_output=True,
            )
            out = json.loads((runner / "nightly-sarif" / "biome.sarif").read_text())
        location = out["runs"][0]["results"][0]["locations"][0]
        self.assertEqual(
            "src/a.js", location["physicalLocation"]["artifactLocation"]["uri"]
        )

    def test_gitleaks_runs_nightly_on_the_whole_tree_and_reports(self) -> None:
        """The check's own step, retargeted: whole tree, SARIF, never fails on findings."""
        import yaml  # noqa: PLC0415

        [scan] = [s for s in self.sink_job_steps() if s.get("id") == "gitleaks"]
        [original] = [
            s
            for s in yaml.safe_load(self.org_ci)["jobs"]["scanners"]["steps"]
            if s.get("id") == "gitleaks"
        ]
        self.assertEqual(original["run"], scan["run"], "reused verbatim")
        self.assertEqual("${{ !cancelled() }}", scan["if"])
        env = scan["env"]
        self.assertEqual("dir", env["GITLEAKS_TARGET"])
        self.assertEqual("false", env["GITLEAKS_FINDINGS_FAIL"])
        self.assertEqual(sink.GITLEAKS_SARIF, env["GITLEAKS_SARIF"])
        self.assertEqual("nightly", env["EVENT_NAME"])
        self.assertEqual("", env["PR_BASE"])
        self.assertEqual("${{ matrix.revision }}", env["EVENT_SHA"])
        self.assertNotIn(
            "gitleaks", sink.ADVISORY_CATEGORIES, "counted: it blocks on PRs"
        )
        self.assertNotIn("continue-on-error", scan)

    def test_a_changed_gitleaks_mode_line_is_refused(self) -> None:
        moved = self.org_ci.replace("GITLEAKS_TARGET: git\n", "GITLEAKS_TARGET: tree\n")
        with self.assertRaises(sink.SinkError):
            sink.gitleaks_steps(moved)
        with self.assertRaises(sink.SinkError):
            sink.gitleaks_steps(
                self.org_ci.replace(
                    "# --- scanner: gitleaks ---", "# --- scanner: secrets ---"
                )
            )

    def test_the_hygiene_checks_run_nightly_on_every_file_and_report(self) -> None:
        import yaml  # noqa: PLC0415

        steps = self.sink_job_steps()
        jobs = yaml.safe_load(self.org_ci)["jobs"]
        for job, identifier in sink.HYGIENE_CHECKS:
            with self.subTest(check=job):
                [original] = [
                    s for s in jobs["scanners"]["steps"] if s.get("id") == identifier
                ]
                [inlined] = [s for s in steps if s.get("id") == identifier]
                self.assertEqual(original["run"], inlined["run"], "reused verbatim")
                self.assertEqual("${{ !cancelled() }}", inlined["if"])
                self.assertEqual("nightly", inlined["env"]["EVENT_NAME"])
                self.assertEqual("", inlined["env"]["PR_BASE"])
                self.assertEqual("false", inlined["env"]["FINDINGS_FAIL"])
                self.assertEqual(
                    f"${{{{ runner.temp }}}}/nightly-sarif/{job}.sarif",
                    inlined["env"]["SARIF"],
                )
                self.assertNotIn(job, sink.ADVISORY_CATEGORIES)

    def test_a_missing_hygiene_job_is_refused(self) -> None:
        with self.assertRaises(sink.SinkError):
            sink.hygiene_steps(
                self.org_ci.replace(
                    "# --- scanner: sha-pins ---", "# --- scanner: pins ---"
                )
            )

    def test_codeql_runs_nightly_on_the_whole_tree_as_the_check_does(self) -> None:
        """The check's own scope, install and analyze steps, with no base."""
        import yaml  # noqa: PLC0415

        steps = self.sink_job_steps()
        original = {
            s.get("id"): s
            for s in yaml.safe_load(self.org_ci)["jobs"]["codeql"]["steps"]
        }
        for identifier in sink.CODEQL_STEPS:
            with self.subTest(step=identifier):
                [inlined] = [s for s in steps if s.get("id") == identifier]
                self.assertEqual(original[identifier]["run"], inlined["run"])
                # The class gate is dropped; a step that also needs a language
                # in scope keeps that condition (AGENTS.md §60).
                expected = "${{ !cancelled() }}"
                if identifier != "codeql_scope":
                    expected = (
                        "${{ !cancelled() && "
                        "steps.codeql_scope.outputs.languages != '' }}"
                    )
                self.assertEqual(expected, inlined["if"])
        [scope] = [s for s in steps if s.get("id") == "codeql_scope"]
        self.assertEqual("nightly", scope["env"]["EVENT_NAME"])
        for key in ("PR_BASE", "MERGE_GROUP_BASE", "PUSH_BEFORE"):
            self.assertEqual("", scope["env"][key], "no base: the whole tree")
        self.assertFalse([s for s in steps if s.get("id") == "codeql_verdict"])
        [project] = [
            s
            for s in steps
            if s.get("name") == "Project CodeQL's SARIF for code scanning"
        ]
        self.assertIn('nightly-sarif/codeql-${language}.sarif"', project["run"])
        self.assertTrue(project["run"].count("head-${language}.sarif"))
        self.assertNotIn("codeql", sink.ADVISORY_CATEGORIES)

    def test_a_missing_codeql_job_or_step_is_refused(self) -> None:
        with self.assertRaises(sink.SinkError):
            sink.codeql_steps(self.org_ci.replace("\n  codeql:\n", "\n  scanning:\n"))
        with self.assertRaises(sink.SinkError):
            sink.codeql_steps(
                self.org_ci.replace("id: codeql_install\n", "id: install\n")
            )

    def test_actionlint_runs_nightly_on_every_workflow_and_reports(self) -> None:
        """The check's own steps: no base, every workflow, SARIF, counted."""
        import yaml  # noqa: PLC0415

        steps = self.sink_job_steps()
        original = {
            s.get("id"): s
            for s in yaml.safe_load(self.org_ci)["jobs"]["scanners"]["steps"]
        }
        for identifier in sink.ACTIONLINT_STEPS:
            with self.subTest(step=identifier):
                [inlined] = [s for s in steps if s.get("id") == identifier]
                self.assertEqual(original[identifier]["run"], inlined["run"])
                self.assertIn("!cancelled()", inlined["if"])
        [scope] = [s for s in steps if s.get("id") == "actionlint_scope"]
        self.assertEqual("nightly", scope["env"]["EVENT_NAME"])
        self.assertEqual("", scope["env"]["PR_BASE"])
        [check] = [s for s in steps if s.get("id") == "actionlint_check"]
        self.assertEqual("false", check["env"]["ACTIONLINT_FINDINGS_FAIL"])
        self.assertEqual(sink.ACTIONLINT_SARIF, check["env"]["ACTIONLINT_SARIF"])
        self.assertNotIn("actionlint", sink.ADVISORY_CATEGORIES)

    def test_a_missing_actionlint_job_or_mode_line_is_refused(self) -> None:
        with self.assertRaises(sink.SinkError):
            sink.actionlint_steps(
                self.org_ci.replace(
                    "# --- scanner: actionlint ---", "# --- scanner: lint ---"
                )
            )
        with self.assertRaises(sink.SinkError):
            sink.actionlint_steps(
                self.org_ci.replace('ACTIONLINT_SARIF: ""', "ACTIONLINT_SARIF: x")
            )

    def test_bandit_runs_nightly_only_on_the_whole_tree_advisory(self) -> None:
        steps = self.sink_job_steps()
        [scan] = [s for s in steps if s.get("id") == "bandit"]
        names = [s.get("name") for s in steps]
        self.assertEqual(
            "${{ !cancelled() && steps.detect.outputs.python == 'true' }}", scan["if"]
        )
        self.assertIn('"bandit[sarif]==1.8.6"', scan["run"])
        self.assertIn(
            "*/tests/*,*/test_*.py", scan["run"], "tests excluded at any depth"
        )
        self.assertIn('-f "${format}"', scan["run"])
        self.assertNotIn("continue-on-error", scan)
        self.assertNotIn("-l", scan["run"].split(), "every severity is reported")
        [keep] = [s for s in steps if s.get("name") == "Keep bandit's full JSON report"]
        self.assertEqual(names.index(scan["name"]) + 1, names.index(keep["name"]))
        self.assertEqual("bandit-${{ matrix.slug }}", keep["with"]["name"])
        self.assertEqual("${{ runner.temp }}/bandit.json", keep["with"]["path"])
        self.assertEqual("error", keep["with"]["if-no-files-found"])
        self.assertIn("bandit", sink.ADVISORY_CATEGORIES)
        import yaml  # noqa: PLC0415

        for job in yaml.safe_load(self.org_ci)["jobs"].values():
            self.assertNotIn("bandit", yaml.safe_dump(job.get("steps", [])).lower())

    def test_the_bandit_step_writes_json_and_sarif_and_skips_nested_tests(self) -> None:
        """Runs the step's own script with the real scanner.

        Skip condition: no ``bandit`` executable on PATH. The step installs
        its pinned bandit at run time, which a unit test cannot (no network);
        a fake scanner would test nothing. The wiring test above runs
        everywhere; this one runs wherever bandit 1.8.6 is installed.
        """
        import shutil  # noqa: PLC0415

        if shutil.which("bandit") is None:
            self.skipTest("no bandit executable on PATH (see the docstring)")
        [scan] = [s for s in self.sink_job_steps() if s.get("id") == "bandit"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("src/app.py", "pkg/tests/test_x.py", "pkg/test_y.py"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(
                    "import subprocess\nsubprocess.call('ls', shell=True)\n",
                    encoding="utf-8",
                )
            fake = root / ".bin" / "python"
            fake.parent.mkdir()
            fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake.chmod(0o755)
            summary = root / ".summary"
            temp = root / ".tmp"
            temp.mkdir()
            completed = subprocess.run(
                ["bash", "-c", scan["run"]],
                cwd=root,
                env={
                    "PATH": f"{fake.parent}:{os.environ['PATH']}",
                    "RUNNER_TEMP": str(temp),
                    "GITHUB_STEP_SUMMARY": str(summary),
                },
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, completed.returncode, completed.stderr)
            report = json.loads((temp / "bandit.json").read_text(encoding="utf-8"))
            files = {r["filename"] for r in report["results"]}
            self.assertEqual({"./src/app.py"}, files)
            sarif_doc = json.loads(
                (temp / "nightly-sarif" / "bandit.sarif").read_text(encoding="utf-8")
            )
            uris = {
                loc["physicalLocation"]["artifactLocation"]["uri"]
                for result in sarif_doc["runs"][0]["results"]
                for loc in result["locations"]
            }
            self.assertEqual({"src/app.py"}, uris)
            self.assertIn(
                "- bandit (nightly, advisory): ", summary.read_text(encoding="utf-8")
            )

    def test_a_missing_biome_job_is_refused(self) -> None:
        with self.assertRaises(sink.SinkError):
            sink.biome_steps(
                self.org_ci.replace(
                    "# --- scanner: biome ---", "# --- scanner: lint ---"
                )
            )

    def test_a_moved_cut_point_is_refused(self) -> None:
        moved = self.scan.replace(
            "- name: Enforce central mode on SDK technical gate", "- name: Enforce it"
        )
        with self.assertRaises(sink.SinkError):
            sink.sink_steps(moved)

    def test_render_check_reports_a_stale_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / sink.SCAN).write_text(self.scan, encoding="utf-8")
            (root / sink.ORG_CI).write_text(self.org_ci, encoding="utf-8")
            (root / sink.WORKFLOW).write_text("stale\n", encoding="utf-8")
            out = io.StringIO()
            with mock.patch.object(sink, "ROOT", root), redirect_stdout(out):
                self.assertEqual(1, sink.main(["render", "--check"]))
                self.assertEqual(0, sink.main(["render"]))
                self.assertEqual(0, sink.main(["render", "--check"]))


#: The environment of a run hosted where ``live_visibility`` answers for the host.
HOST = {target_visibility.HOST_ENV: "example/host"}


class PlanTests(unittest.TestCase):
    def setUp(self) -> None:
        # The host is private, so an entry declared private is planned as well.
        # What a public host leaves out is tests/tools/test_target_visibility.py's.
        self.enterContext(live_visibility(host_private=True))

    def resolved(self, entry: dict[str, Any], env: dict[str, str]) -> dict[str, Any]:
        del env
        return {
            **entry,
            "revision": SHA,
            "slug": entry["repository"].lower().replace("/", "-"),
        }

    def test_every_declared_repository_is_planned(self) -> None:
        with mock.patch.object(sink._canary(), "resolve", self.resolved):
            matrix = sink.plan_matrix(ROOT, "", {})
        names = [leg["name"] for leg in matrix["include"]]
        self.assertIn("Cursor-Governance", names)
        nightly = [e for e in sink._canary().load_declaration(ROOT) if e["nightly"]]
        self.assertEqual(len(names), len(nightly))

    def _declared(self, tmp: str, repositories: list[dict[str, object]]) -> Path:
        pc = sink._canary()
        path = Path(tmp) / pc.DECLARATION
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({"schema": pc.SCHEMA, "repositories": repositories}),
            encoding="utf-8",
        )
        return Path(tmp)

    def test_a_canary_only_repository_is_not_scanned_nightly(self) -> None:
        base = {"branch": "main", "private": False}
        with tempfile.TemporaryDirectory() as tmp:
            root = self._declared(
                tmp,
                [
                    {**base, "repository": "Quantum-L9/a"},
                    {**base, "repository": "Quantum-L9/b", "nightly": False},
                ],
            )
            with mock.patch.object(sink._canary(), "resolve", self.resolved):
                matrix = sink.plan_matrix(root, "", HOST)
            self.assertEqual(["a"], [leg["name"] for leg in matrix["include"]])
            with self.assertRaises(sink.SinkError):
                sink.plan_matrix(root, "Quantum-L9/b", HOST)

    def test_a_nightly_only_repository_is_scanned_nightly(self) -> None:
        # "canary": false leaves an entry out of the promotion canary only.
        base = {"branch": "main", "private": True}
        with tempfile.TemporaryDirectory() as tmp:
            root = self._declared(
                tmp, [{**base, "repository": "Quantum-L9/a", "canary": False}]
            )
            with mock.patch.object(sink._canary(), "resolve", self.resolved):
                self.assertEqual(
                    ["a"],
                    [
                        leg["name"]
                        for leg in sink.plan_matrix(root, "", HOST)["include"]
                    ],
                )
                narrowed = sink.plan_matrix(root, "quantum-l9/a", HOST)
            self.assertEqual(["a"], [leg["name"] for leg in narrowed["include"]])

    def test_the_shipped_declaration_plans_twenty_nightly_legs(self) -> None:
        # Twenty-eight until 2026-12-30: the eight private repositories left the
        # declaration, because this public repository published their names,
        # logs and findings (AGENTS.md §111). Planned as Core is: a public host.
        with (
            live_visibility(),
            mock.patch.object(sink._canary(), "resolve", self.resolved),
        ):
            matrix = sink.plan_matrix(ROOT, "", {})
        names = [leg["name"] for leg in matrix["include"]]
        self.assertEqual(20, len(names))
        # .github keeps its canary leg and is now scanned nightly as well.
        self.assertIn(".github", names)
        self.assertIn("l9-semantic-compiler-engine", names)
        # CIA-NIGHTLY-CODEQL-ADMIT-10: the public ones of the operator's ten.
        planned = {leg["repository"] for leg in matrix["include"]}
        for repository in (
            "Quantum-L9/SEO-Bot",
            "Quantum-L9/Website-Bot",
            "Quantum-L9/l9-graphiti-memory",
            "Quantum-L9/l9-observability-core",
            "Quantum-L9/l9-pr-repair",
            "Quantum-L9/Gate_SDK",
        ):
            self.assertIn(repository, planned)

    def test_one_repository_narrows_the_plan(self) -> None:
        with mock.patch.object(sink._canary(), "resolve", self.resolved):
            matrix = sink.plan_matrix(ROOT, "quantum-l9/cursor-governance", {})
        self.assertEqual(
            ["Quantum-L9/Cursor-Governance"],
            [leg["repository"] for leg in matrix["include"]],
        )

    def test_an_undeclared_repository_is_refused(self) -> None:
        with self.assertRaises(sink.SinkError):
            sink.plan_matrix(ROOT, "Quantum-L9/Elsewhere", {})

    def test_plan_writes_the_matrix_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            env = {
                "GITHUB_OUTPUT": str(output),
                "L9_NIGHTLY_REPOSITORY": "Quantum-L9/Cursor-Governance",
            }
            with (
                mock.patch.dict("os.environ", env),
                mock.patch.object(sink._canary(), "resolve", self.resolved),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(0, sink.main(["plan"]))
            line, unresolved = output.read_text(encoding="utf-8").splitlines()
        self.assertTrue(line.startswith("matrix="))
        self.assertEqual("unresolved=", unresolved)
        self.assertEqual(
            "Cursor-Governance", json.loads(line[7:])["include"][0]["name"]
        )

    def _plan_two(self, failing: set[str]) -> tuple[int, dict[str, str], str]:
        """Run ``plan`` over two declared repositories, ``failing`` unresolvable."""
        pc = sink._canary()

        def resolve(entry: dict[str, Any], env: dict[str, str]) -> dict[str, Any]:
            if entry["repository"] in failing:
                raise pc.CanaryError(
                    f"cannot resolve {entry['repository']}@main: git ls-remote "
                    "exited 128: remote: Repository not found."
                )
            return self.resolved(entry, env)

        base = {"branch": "main", "private": True}
        with tempfile.TemporaryDirectory() as tmp:
            root = self._declared(
                tmp,
                [
                    {**base, "repository": "Quantum-L9/a"},
                    {**base, "repository": "Quantum-L9/b"},
                ],
            )
            output = Path(tmp) / "out"
            err = io.StringIO()
            with (
                mock.patch.dict("os.environ", {"GITHUB_OUTPUT": str(output)}),
                mock.patch.object(sink, "ROOT", root),
                mock.patch.object(pc, "resolve", resolve),
                redirect_stdout(io.StringIO()),
                redirect_stderr(err),
            ):
                code = sink.main(["plan"])
            outputs = {}
            if output.exists():
                for line in output.read_text(encoding="utf-8").splitlines():
                    key, _, value = line.partition("=")
                    outputs[key] = value
        return code, outputs, err.getvalue()

    def test_one_unresolvable_repository_does_not_stop_the_others(self) -> None:
        # 2026-12-11: one private head the read token could not see aborted
        # the whole plan, and no repository was scanned or tested that night.
        code, outputs, err = self._plan_two({"Quantum-L9/b"})
        self.assertEqual(0, code, err)
        self.assertEqual(
            ["a"], [leg["name"] for leg in json.loads(outputs["matrix"])["include"]]
        )
        [miss] = json.loads(outputs["unresolved"])
        self.assertEqual("Quantum-L9/b", miss["repository"])
        self.assertIn("Repository not found", miss["error"])
        self.assertIn("::error::nightly sink: cannot resolve Quantum-L9/b@main", err)

    def test_the_strict_plan_matrix_still_refuses_an_unresolved_head(self) -> None:
        pc = sink._canary()

        def resolve(entry: dict[str, Any], env: dict[str, str]) -> dict[str, Any]:
            raise pc.CanaryError(f"cannot resolve {entry['repository']}@main")

        with tempfile.TemporaryDirectory() as tmp:
            root = self._declared(
                tmp, [{"branch": "main", "private": True, "repository": "Quantum-L9/a"}]
            )
            with (
                mock.patch.object(pc, "resolve", resolve),
                self.assertRaisesRegex(sink.SinkError, "Quantum-L9/a"),
            ):
                sink.plan_matrix(root, "", HOST)

    def test_every_repository_unresolvable_plans_no_leg_and_names_each(self) -> None:
        code, outputs, err = self._plan_two({"Quantum-L9/a", "Quantum-L9/b"})
        self.assertEqual(0, code, err)
        self.assertEqual("", outputs["matrix"])
        self.assertEqual(
            ["Quantum-L9/a", "Quantum-L9/b"],
            [m["repository"] for m in json.loads(outputs["unresolved"])],
        )

    def test_every_repository_resolved_leaves_unresolved_empty(self) -> None:
        code, outputs, err = self._plan_two(set())
        self.assertEqual(0, code, err)
        self.assertEqual("", outputs["unresolved"])
        self.assertEqual(2, len(json.loads(outputs["matrix"])["include"]))

    def test_an_unresolved_repository_fails_the_run_by_name(self) -> None:
        """Both nightly workflows run the resolvable legs and fail the run on
        each unresolved repository, never green (rules: no false green)."""
        for name, legs in (
            ("nightly-sink.yml", "sink"),
            ("nightly-full-suite.yml", "suite"),
        ):
            with self.subTest(workflow=name):
                jobs = yaml.safe_load(
                    (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
                )["jobs"]
                self.assertEqual(
                    "${{ steps.plan.outputs.unresolved }}",
                    jobs["plan"]["outputs"]["unresolved"],
                )
                self.assertEqual("needs.plan.outputs.matrix != ''", jobs[legs]["if"])
                job = jobs["unresolved"]
                self.assertEqual("plan", job["needs"])
                self.assertEqual("needs.plan.outputs.unresolved != ''", job["if"])
                self.assertNotIn("continue-on-error", job)
                [step] = job["steps"]
                misses = [
                    {"repository": "Quantum-L9/Cursor-Governance", "error": "gone"},
                    {"repository": "Quantum-L9/Example", "error": "gone"},
                ]
                completed = subprocess.run(
                    ["bash", "-c", step["run"]],
                    env={"PATH": os.environ["PATH"], "UNRESOLVED": json.dumps(misses)},
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(1, completed.returncode, completed.stderr)
                for miss in misses:
                    self.assertIn(
                        f"::error::nightly plan: {miss['repository']} was not run",
                        completed.stdout,
                    )

    def test_the_ratchet_reads_the_ledger_the_scan_was_given(self) -> None:
        workflow = WorkflowTests.committed
        self.assertIn(
            "L9_FINDING_WAIVERS: ${{ steps.gov.outputs['finding-waivers'] }}", workflow
        )
        self.assertIn('--ledger "${L9_FINDING_WAIVERS}"', workflow)
        self.assertFalse(
            (ROOT / ".l9/nightly-ratchet-waivers.json").exists(), "no second ledger"
        )


# --- Campaign ci-core-analyze-01 lane L4 (F5): acceptance tests, audit A3 -----

GITHUB_BODY_LIMIT = 65_536
RUN_URL = "https://github.com/Quantum-L9/l9-ci-core/actions/runs/1"
VALIDATION_FAILED = {
    "message": "Validation Failed",
    "errors": [
        {
            "resource": "Issue",
            "code": "custom",
            "field": "body",
            "message": "body is too long (maximum is 65536 characters)",
        }
    ],
    "documentation_url": "https://docs.github.com/rest/issues/issues#create-an-issue",
}
# A token-shaped string GitHub would never send back, planted in a response.
PLANTED_TOKEN = "ghp_" + "A1b2C3d4" * 4 + "Zz9Y"


class RefusingGitHub(FakeGitHub):
    """FakeGitHub that answers one issue endpoint with an error response."""

    def __init__(self, method: str, suffix: str, status: int, body: Any) -> None:
        super().__init__()
        self.refuse = (method, suffix, status, body)

    def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        refused_method, suffix, status, response = self.refuse
        if method == refused_method and path.endswith(suffix):
            self.calls.append((method, path, body))
            return status, response
        return super().__call__(method, path, body)


def many_alerts(count: int) -> list[dict[str, Any]]:
    """``count`` open alerts, each listed in the issue on its own long line."""

    return [
        alert(number, rule=f"python.lang.security.audit.rule-{number:05d}")
        for number in range(1, count + 1)
    ]


class A3IssueBodyTests(unittest.TestCase):
    """Lane L4 (EVIDENCE F5): log GitHub's refusal, bound the rolling issue body.

    Spec: docs/campaigns/ci-core-analyze-01/lanes/L4-sink-issue-body.md,
    acceptance criteria 1-5. Written failing first by the auditor (A3).
    """

    def run_report(self, github: FakeGitHub) -> dict[str, Any]:
        return sink.report(
            github, REPO, SHA, "refs/heads/main", CREATOR, [], {}, "2026-12-01", RUN_URL
        )

    def assert_names_github_reason(self, error: sink.SinkError) -> None:
        text = str(error)
        self.assertIn("HTTP 422", text)
        self.assertIn("Validation Failed", text)
        self.assertIn("body is too long (maximum is 65536 characters)", text)

    # 1. GitHub's response body reaches the SinkError text.

    def test_a3_open_issue_422_reports_github_message_and_errors(self) -> None:
        github = RefusingGitHub("POST", "/issues", 422, VALIDATION_FAILED)
        with self.assertRaises(sink.SinkError) as raised:
            sink._upsert_issue(github, REPO, None, "body")
        self.assert_names_github_reason(raised.exception)

    def test_a3_update_issue_422_reports_github_message_and_errors(self) -> None:
        github = RefusingGitHub("PATCH", "/issues/7", 422, VALIDATION_FAILED)
        github.issues = [{"number": 7, "body": sink.ISSUE_MARKER}]
        with self.assertRaises(sink.SinkError) as raised:
            sink._upsert_issue(github, REPO, github.issues[0], "body")
        self.assert_names_github_reason(raised.exception)

    def test_a3_ratchet_comment_422_reports_github_message_and_errors(self) -> None:
        github = RefusingGitHub("POST", "/comments", 422, VALIDATION_FAILED)
        github.alerts = [alert(1)]
        self.run_report(github)
        github.alerts = [alert(1), alert(2)]
        with self.assertRaises(sink.SinkError) as raised:
            self.run_report(github)
        self.assert_names_github_reason(raised.exception)

    # 2. The excerpt is bounded and never carries secret material.

    def test_a3_refusal_excerpt_is_bounded_and_carries_no_token(self) -> None:
        response = {
            "message": f"Validation Failed {PLANTED_TOKEN}",
            "errors": [
                {"code": "custom", "message": "body is too long " + "x" * 200_000},
                {"code": "custom", "message": f"token={PLANTED_TOKEN}"},
            ],
        }
        github = RefusingGitHub("POST", "/issues", 422, response)
        with self.assertRaises(sink.SinkError) as raised:
            sink._upsert_issue(github, REPO, None, "body")
        text = str(raised.exception)
        self.assertIn("HTTP 422", text)
        self.assertIn("Validation Failed", text)
        self.assertNotIn(PLANTED_TOKEN, text)
        self.assertLess(len(text), 10_000, "the excerpt of GitHub's body is bounded")

    # 3. A body over GitHub's limit is truncated; the snapshot is intact.

    def test_a3_large_render_is_bounded_and_keeps_the_full_snapshot(self) -> None:
        github = FakeGitHub()
        github.alerts = many_alerts(3000)
        self.run_report(github)
        [created] = github.rolling_opened()
        body = created["body"]
        self.assertLessEqual(len(body), GITHUB_BODY_LIMIT)
        self.assertTrue(body.startswith(sink.ISSUE_MARKER), "the marker is intact")
        self.assertEqual(
            {
                "schema": sink.SNAPSHOT_SCHEMA,
                "night": "2026-12-01",
                "commit": SHA,
                "alerts": list(range(1, 3001)),
                "categories": {"python": list(range(1, 3001))},
            },
            sink.snapshot_of(body),
            "the snapshot equals the untruncated render's snapshot",
        )
        listed = body.count("- [#")
        self.assertGreater(listed, 0, "the listing is truncated, not dropped")
        omitted = 3000 - listed
        self.assertGreater(omitted, 0)
        self.assertIn(str(omitted), body, "the marker names the omitted count")
        self.assertIn("omitted", body.lower())
        self.assertIn(RUN_URL, body, "the marker says where the full set is")

    def test_a3_the_next_night_reads_the_truncated_issue_snapshot(self) -> None:
        github = FakeGitHub()
        github.alerts = many_alerts(3000)
        self.run_report(github)
        again = self.run_report(github)
        self.assertEqual(
            (3000, [], "pass"),
            (again["previous_open"], again["new"], again["ratchet"]),
        )
        [patched] = github.made("PATCH", "/issues/7")
        self.assertLessEqual(len(patched["body"]), GITHUB_BODY_LIMIT)

    def test_a3_render_itself_never_exceeds_the_limit(self) -> None:
        alerts = {
            n: {
                "category": "l9-central/python/",
                "rule": f"python.lang.security.audit.rule-{n:05d}",
                "severity": "high",
                "path": f"src/package/module_{n:05d}.py",
                "line": str(n),
                "url": f"https://github.com/{REPO}/security/code-scanning/{n}",
            }
            for n in range(1, 2001)
        }
        verdict = sink.judge(None, alerts, {})
        body = sink.render(
            REPO, SHA, ["@quantum-l9/core"], alerts, verdict, "2026-12-01", RUN_URL
        )
        self.assertLessEqual(len(body), GITHUB_BODY_LIMIT)
        self.assertEqual(list(range(1, 2001)), sink.snapshot_of(body)["alerts"])

    # 4. A render under the limit is byte-identical to today's.

    def test_a3_small_render_is_byte_identical(self) -> None:
        alerts = {
            n: {
                "category": "l9-central/python/",
                "rule": f"rule-{n}",
                "severity": "high",
                "path": f"src/m{n}.py",
                "line": str(n),
                "url": f"https://github.com/{REPO}/security/code-scanning/{n}",
            }
            for n in (1, 2, 3, 4)
        }
        alerts[5] = dict(
            alerts[1],
            category="l9-central/biome/",
            url=f"https://github.com/{REPO}/security/code-scanning/5",
        )
        previous = {"schema": sink.SNAPSHOT_SCHEMA, "alerts": [1, 2, 9]}
        verdict = sink.judge(previous, alerts, {4: "w-1"}, {5})
        body = sink.render(
            REPO, SHA, ["@quantum-l9/core"], alerts, verdict, "2026-12-01", RUN_URL
        )
        url = f"https://github.com/{REPO}/security/code-scanning"
        expected = (
            "<!-- l9-nightly-findings -->\n"
            f"Core's nightly central scan of `{REPO}` main (no baseline, whole tree).\n"
            "Findings live in code scanning; this issue tracks them night over night.\n"
            "\n"
            "- Owner: @quantum-l9/core\n"
            f"- Night: 2026-12-01, commit `aaaaaaaaaaaa`, run {RUN_URL}\n"
            "- Semgrep, open in code scanning: **3**\n"
            "- All counted tools, open in code scanning: **3** (previous night 3)\n"
            "- New: 1 · Fixed: 1\n"
            "- Waived (central finding-waiver ledger, not counted): 1\n"
            "- Advisory tools (reported, never counted): 1 (biome 1)\n"
            "- Ratchet: **pass**\n"
            "\n"
            "### New\n"
            "\n"
            f"- [#3]({url}/3) `rule-3` (high) in `src/m3.py`\n"
            "\n"
            "### Fixed\n"
            "\n"
            "- #9\n"
            "\n"
            "### Still open\n"
            "\n"
            f"- [#1]({url}/1) `rule-1` (high) in `src/m1.py`\n"
            f"- [#2]({url}/2) `rule-2` (high) in `src/m2.py`\n"
            "\n"
            "### Waived\n"
            "\n"
            f"- [#4]({url}/4) `rule-4` (high) in `src/m4.py` — waiver `w-1`\n"
            "\n"
            "### Advisory (not counted)\n"
            "\n"
            f"- [#5]({url}/5) `rule-1` (high) in `src/m1.py`\n"
            "\n"
            '<!-- l9-nightly-snapshot {"alerts": [1, 2, 3], '
            '"categories": {"python": [1, 2, 3]}, "commit": '
            f'"{SHA}", "night": "2026-12-01", '
            '"schema": "l9.nightly-findings-snapshot/v1"} -->\n'
        )
        self.assertEqual(expected, body)

    # 5. A snapshot that alone exceeds the limit fails closed; nothing posted.

    def test_a3_snapshot_over_the_limit_fails_closed_posting_nothing(self) -> None:
        github = FakeGitHub()
        github.alerts = many_alerts(12_000)
        with self.assertRaises(sink.SinkError) as raised:
            self.run_report(github)
        self.assertIn("snapshot", str(raised.exception).lower())
        self.assertEqual([], github.made("POST", "/issues"), "no partial snapshot")
        self.assertEqual([], [c for c in github.calls if c[0] == "PATCH"])


# --- Campaign ci-core-analyze-01 lane L5 part (a) (F7): tracked files only ----

SDK_SOURCE = ".l9/runtime/sdk/source/x.py"
TRACKED = "app/x.py"


def location(uri: str, *, base: str | None = None) -> dict[str, Any]:
    artifact: dict[str, Any] = {"uri": uri}
    if base is not None:
        artifact["uriBaseId"] = base
        artifact["index"] = 0
    return {
        "physicalLocation": {
            "artifactLocation": artifact,
            "region": {"startLine": 1, "startColumn": 1},
        }
    }


def tool_result(tool: str, uri: str) -> dict[str, Any]:
    """One result in the SARIF shape each nightly producer writes.

    Sources: semgrep, the SDK's ``bundle project-sarif``
    (l9_ci/integration/sarif.py: ``artifactLocation.uri`` is the normalized
    repository-relative path); CodeQL, ``uriBaseId: %SRCROOT%`` plus an artifact
    index; gitleaks, actionlint, no-bytecode and sha-pins, the org-ci.yml
    projections (a bare relative ``uri``, ``./`` stripped); bandit, a real
    ``bandit[sarif]==1.8.6 -r . -f sarif`` run (a bare relative ``uri`` with a
    region snippet).
    """
    rule = {
        "python": "l9.runtime.sdk.source.l9.baseline.python.sql-string-format",
        "codeql-python": "py/command-line-injection",
        "actionlint": "actionlint",
        "gitleaks": "generic-api-key",
        "no-bytecode": "no-bytecode",
        "sha-pins": "sha-pins",
        "bandit": "B602",
    }[tool]
    loc = location(uri, base="%SRCROOT%" if tool.startswith("codeql-") else None)
    if tool == "bandit":
        loc["physicalLocation"]["region"]["snippet"] = {"text": "x\n"}
    return {
        "ruleId": rule,
        "level": "error",
        "message": {"text": f"{tool} finding"},
        "locations": [loc],
    }


TOOLS = (
    "python",
    "codeql-python",
    "actionlint",
    "gitleaks",
    "no-bytecode",
    "sha-pins",
    "bandit",
)


def tool_sarif(tool: str, *uris: str) -> dict[str, Any]:
    return {
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": {"name": tool}},
                "results": [tool_result(tool, uri) for uri in uris],
            }
        ],
    }


def uris_of(document: Mapping[str, Any]) -> list[str]:
    return [
        result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        for run in document["runs"]
        for result in run.get("results", [])
    ]


class L5aTrackedFilesOnlyTests(unittest.TestCase):
    """Lane L5 part (a) (EVIDENCE F7): judge and upload tracked files only.

    Spec: docs/campaigns/ci-core-analyze-01/lanes/L5-sink-scan-scope.md, part
    (a) items 1-4, and operator decision D7 (a). Written failing first by the
    auditor. The contract these tests fix for the builder:

    - ``sink.tracked_files(workspace) -> frozenset[str]``: ``git ls-files`` of
      the scanned consumer checkout, repository-relative POSIX paths.
    - ``sink.tracked_only(sarif, tracked) -> (document, dropped)``: one place,
      tool-agnostic; a new document without the results whose primary location
      is not a tracked path, and how many it dropped. The input is untouched.
    - ``sink.publish(..., tracked=...)`` applies it before every upload, and
      each upload record carries ``"dropped"`` for its category.
    - ``sink.render(..., dropped=...)`` / ``sink.report(..., dropped=...)``
      take ``{category: count}`` and the rolling issue states each category's
      dropped count; the machine snapshot is unchanged in format and value.

    Item 4, decided here: **fail-closed.** A result with no location, or with a
    location that cannot be resolved against the tracked list (no ``uri``, an
    absolute or ``file:`` URI, a ``..`` escape, or a ``uriBaseId`` other than
    the source root), raises ``SinkError`` naming its category, and nothing is
    uploaded. Reason: operator decision D1b ("Unknown stays fail-closed"); a
    count would still hide which file the finding is in, and keeping it would
    judge a location nobody can attribute to the consumer.
    """

    tracked = frozenset({TRACKED, "src/b.py", ".github/workflows/ci.yml"})

    def test_l5a_untracked_sdk_source_is_dropped_and_counted_per_tool(self) -> None:
        for tool in TOOLS:
            with self.subTest(tool=tool):
                document = tool_sarif(tool, SDK_SOURCE, TRACKED)
                out, dropped = sink.tracked_only(document, self.tracked)
                self.assertEqual(1, dropped)
                self.assertEqual([TRACKED], uris_of(out))
                self.assertEqual([SDK_SOURCE, TRACKED], uris_of(document))

    def test_l5a_tracked_results_are_kept_per_tool(self) -> None:
        for tool in TOOLS:
            with self.subTest(tool=tool):
                document = tool_sarif(tool, TRACKED, "src/b.py")
                out, dropped = sink.tracked_only(document, self.tracked)
                self.assertEqual(0, dropped)
                self.assertEqual([TRACKED, "src/b.py"], uris_of(out))

    def test_l5a_publish_drops_before_upload_and_reports_per_category(self) -> None:
        github = FakeGitHub()
        github.processing = ["complete"] * len(TOOLS)
        files = {
            tool: tool_sarif(tool, SDK_SOURCE, SDK_SOURCE, TRACKED) for tool in TOOLS
        }
        results = sink.publish(
            github,
            REPO,
            SHA,
            "refs/heads/main",
            files,
            sleep=lambda _: None,
            tracked=self.tracked,
        )
        self.assertEqual(
            {tool: 2 for tool in TOOLS}, {r["name"]: r["dropped"] for r in results}
        )
        uploads = github.made("POST", "/code-scanning/sarifs")
        self.assertEqual(len(TOOLS), len(uploads))
        for body in uploads:
            sent = json.loads(gzip.decompress(base64.b64decode(body["sarif"])))
            self.assertEqual([TRACKED], uris_of(sent))

    def test_l5a_tracked_files_is_git_ls_files_of_the_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app").mkdir()
            (root / TRACKED).write_text("x = 1\n", encoding="utf-8")
            (root / SDK_SOURCE).parent.mkdir(parents=True)
            (root / SDK_SOURCE).write_text("x = 1\n", encoding="utf-8")
            env = {
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_NOSYSTEM": "1",
                "PATH": os.environ.get("PATH", ""),
            }
            for command in (
                ["git", "init", "-q"],
                ["git", "add", TRACKED],
            ):
                subprocess.run(command, cwd=root, env=env, check=True)
            self.assertEqual(frozenset({TRACKED}), sink.tracked_files(root))

    def test_l5a_unlocated_or_unresolvable_results_fail_closed(self) -> None:
        unlocated = {"ruleId": "r", "message": {"text": "m"}}
        cases = {
            "no locations": unlocated,
            "empty locations": {**unlocated, "locations": []},
            "no uri": {
                **unlocated,
                "locations": [{"physicalLocation": {"artifactLocation": {}}}],
            },
            "absolute file uri": {
                **unlocated,
                "locations": [location("file:///home/runner/work/r/r/app/x.py")],
            },
            "absolute path": {**unlocated, "locations": [location("/etc/x.py")]},
            "escapes the root": {**unlocated, "locations": [location("../x.py")]},
            "unknown base": {
                **unlocated,
                "locations": [location(TRACKED, base="%OTHER%")],
            },
        }
        for name, result in cases.items():
            with self.subTest(case=name):
                document = tool_sarif("python", TRACKED)
                document["runs"][0]["results"].append(result)
                github = FakeGitHub()
                with self.assertRaises(sink.SinkError) as raised:
                    sink.publish(
                        github,
                        REPO,
                        SHA,
                        "refs/heads/main",
                        {"python": document},
                        sleep=lambda _: None,
                        tracked=self.tracked,
                    )
                self.assertIn("python", str(raised.exception))
                self.assertEqual([], github.made("POST", "/code-scanning/sarifs"))

    def render_with(self, dropped: Mapping[str, int] | None) -> str:
        alerts = {
            1: {
                "category": "l9-central/python/",
                "line": "1",
                "rule": "r",
                "severity": "high",
                "path": "src/a.py",
                "url": "u",
            }
        }
        kwargs = {} if dropped is None else {"dropped": dropped}
        return sink.render(
            REPO,
            SHA,
            [],
            alerts,
            sink.judge(None, alerts, {}),
            "2026-12-02",
            "https://github.com/Quantum-L9/l9-ci-core/actions/runs/1",
            **kwargs,
        )

    def test_l5a_rendered_issue_states_dropped_count_per_category(self) -> None:
        dropped = {"python": 469, "bandit": 12, "codeql-python": 3}
        body = self.render_with(dropped)
        lines = body.splitlines()
        for category, count in dropped.items():
            with self.subTest(category=category):
                self.assertTrue(
                    [
                        line
                        for line in lines
                        if category in line
                        and str(count) in line
                        and "untracked" in line.lower()
                    ],
                    f"no line states {category}'s {count} untracked results",
                )
        self.assertEqual(
            sink.snapshot_of(self.render_with(None)),
            sink.snapshot_of(body),
            "the snapshot round-trips unchanged",
        )
        self.assertEqual(1, len(sink.SNAPSHOT.findall(body)))

    def test_l5a_report_carries_dropped_counts_into_the_issue(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(1)]
        sink.report(
            github,
            REPO,
            SHA,
            "refs/heads/main",
            CREATOR,
            [],
            {},
            "2026-12-02",
            "https://github.com/Quantum-L9/l9-ci-core/actions/runs/1",
            dropped={"python": 7},
        )
        [created] = github.rolling_opened()
        self.assertTrue(
            [
                line
                for line in created["body"].splitlines()
                if "python" in line and "7" in line and "untracked" in line.lower()
            ]
        )
        self.assertIsNotNone(sink.snapshot_of(created["body"]))

    def test_l5a_rendered_bandit_exclude_contains_the_sdk_runtime(self) -> None:
        scan = (ROOT / sink.SCAN).read_text(encoding="utf-8")
        org_ci = (ROOT / sink.ORG_CI).read_text(encoding="utf-8")
        rendered = sink.render_workflow(scan, org_ci)
        committed = (ROOT / sink.WORKFLOW).read_text(encoding="utf-8")
        self.assertEqual(committed, rendered, "the committed workflow is the render")
        import yaml  # noqa: PLC0415

        steps = yaml.safe_load(committed)["jobs"]["sink"]["steps"]
        [bandit] = [s for s in steps if s.get("id") == "bandit"]
        [exclude] = [
            line.strip()
            for line in bandit["run"].splitlines()
            if line.strip().startswith("exclude=")
        ]
        self.assertIn("./.l9/runtime", exclude.split("=", 1)[1].strip('"').split(","))


# --- Lane L5 part (a): command line and workflow wiring (builder) -------------
# The auditor's L5aTrackedFilesOnlyTests above fix the library contract; these
# fix how the generated workflow reaches it: publish reads the checkout's
# tracked files from --workspace and writes each category's dropped count to
# --dropped-file, report reads that file into the rolling issue, and the two
# steps name the same file.


def l5a_result(uri: str) -> dict[str, Any]:
    return {
        "ruleId": "r",
        "message": {"text": "m"},
        "locations": [{"physicalLocation": {"artifactLocation": {"uri": uri}}}],
    }


def l5a_document(*uris: str) -> dict[str, Any]:
    return {
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": {"name": "Semgrep"}},
                "results": [l5a_result(uri) for uri in uris],
            }
        ],
    }


def l5a_git_workspace(root: Path) -> None:
    for name in (TRACKED, SDK_SOURCE):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x = 1\n", encoding="utf-8")
    env = {
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "PATH": os.environ.get("PATH", ""),
    }
    for command in (["git", "init", "-q"], ["git", "add", TRACKED]):
        subprocess.run(command, cwd=root, env=env, check=True)


class L5aPublishCommandTests(unittest.TestCase):
    def run_publish(self, tmp: Path, extra: list[str]) -> tuple[int, FakeGitHub]:
        github = FakeGitHub()
        github.processing = ["complete"]
        args = [
            "publish",
            "--repository",
            REPO,
            "--commit",
            SHA,
            "--sarif-dir",
            str(tmp / "sarif"),
            *extra,
        ]
        with (
            mock.patch.dict("os.environ", {sink.TOKEN_ENV: "t"}),
            mock.patch.object(
                sink.nightly_apply, "http_transport", return_value=github
            ),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            return sink.main(args), github

    def test_publish_drops_untracked_and_writes_the_counts(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            workspace = tmp / "consumer"
            workspace.mkdir()
            l5a_git_workspace(workspace)
            (tmp / "sarif").mkdir()
            (tmp / "sarif" / "python.sarif").write_text(
                json.dumps(l5a_document(SDK_SOURCE, SDK_SOURCE, TRACKED))
            )
            dropped = tmp / "dropped.json"
            code, github = self.run_publish(
                tmp, ["--workspace", str(workspace), "--dropped-file", str(dropped)]
            )
            self.assertEqual(0, code)
            self.assertEqual({"python": 2}, json.loads(dropped.read_text()))
            [body] = github.made("POST", "/code-scanning/sarifs")
            sent = json.loads(gzip.decompress(base64.b64decode(body["sarif"])))
            uris = [
                r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
                for r in sent["runs"][0]["results"]
            ]
            self.assertEqual([TRACKED], uris)

    def test_publish_emits_not_retired_per_preserved_category(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            workspace = tmp / "consumer"
            workspace.mkdir()
            l5a_git_workspace(workspace)
            (tmp / "sarif").mkdir()
            (tmp / "sarif" / "python.sarif").write_text(
                json.dumps(l5a_document(TRACKED))
            )
            github = FakeGitHub()
            github.processing = ["complete"]
            github.alerts = [
                alert(1, "l9-central/python"),
                alert(2, "l9-central/bandit", tool="bandit"),
                alert(3, "l9-central/typescript", tool="Semgrep"),
            ]
            out = io.StringIO()
            args = [
                "publish",
                "--repository",
                REPO,
                "--commit",
                SHA,
                "--sarif-dir",
                str(tmp / "sarif"),
                "--workspace",
                str(workspace),
            ]
            with (
                mock.patch.dict("os.environ", {sink.TOKEN_ENV: "t"}),
                mock.patch.object(
                    sink.nightly_apply, "http_transport", return_value=github
                ),
                redirect_stdout(out),
                redirect_stderr(io.StringIO()),
            ):
                code = sink.main(args)
            self.assertEqual(0, code)
            text = out.getvalue()
            self.assertIn("NOT_RETIRED", text)
            self.assertIn("`bandit`", text)
            self.assertIn("`typescript`", text)
            self.assertNotIn("`python`", text)
            # Nothing was retired: only python (which had a file) was uploaded.
            self.assertEqual(1, len(github.made("POST", "/code-scanning/sarifs")))

    def first_night(self, answer: tuple[int, Any]) -> tuple[int, FakeGitHub, str, str]:
        """``publish`` when GitHub answers the alerts with ``answer``: the exit code, the
        calls, what it printed and what it printed as an error."""

        class Answers(FakeGitHub):
            def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
                if "/code-scanning/alerts" in path:
                    self.calls.append((method, path, body))
                    return answer
                return super().__call__(method, path, body)

        github = Answers()
        github.processing = ["complete"]
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            (tmp / "consumer").mkdir()
            l5a_git_workspace(tmp / "consumer")
            (tmp / "sarif").mkdir()
            (tmp / "sarif" / "python.sarif").write_text(
                json.dumps(l5a_document(TRACKED))
            )
            args = ["publish", "--repository", REPO, "--commit", SHA, "--sarif-dir",
                    str(tmp / "sarif"), "--workspace", str(tmp / "consumer")]  # fmt: skip
            with (
                mock.patch.dict("os.environ", {sink.TOKEN_ENV: "t"}),
                mock.patch.object(
                    sink.nightly_apply, "http_transport", return_value=github
                ),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                code = sink.main(args)
        return code, github, out.getvalue(), err.getvalue()

    def test_a_repository_s_first_upload_is_not_refused(self) -> None:
        code, github, out, _ = self.first_night((404, {"message": "no analysis found"}))
        self.assertEqual(0, code)
        self.assertEqual(1, len(github.made("POST", "/code-scanning/sarifs")))
        self.assertIn(f"FIRST_UPLOAD {REPO}", out)

    def test_any_other_answer_still_fails_and_says_what_github_said(self) -> None:
        for answer, said in (
            ((404, {"message": "Not Found"}), "(HTTP 404: Not Found)"),
            ((404, None), "(HTTP 404)"),
            ((404, {"message": ["no analysis found"]}), "(HTTP 404)"),
            ((403, {"message": "no analysis found"}), "(HTTP 403: no analysis found)"),
            (
                (403, {"message": "Code scanning is not enabled\n::warning::x"}),
                "(HTTP 403: Code scanning is not enabled ::warning::x)",
            ),
            ((0, None), "(HTTP 0)"),
        ):
            with self.subTest(answer=answer):
                code, github, out, err = self.first_night(answer)
                self.assertNotEqual(0, code)
                self.assertEqual([], github.made("POST", "/code-scanning/sarifs"))
                self.assertIn(said, out + err)
                self.assertNotIn("FIRST_UPLOAD", out)

    def test_after_the_upload_the_same_answer_is_a_failure(self) -> None:
        def missing(_method: str, _path: str, _body: Any) -> tuple[int, Any]:
            return 404, {"message": "no analysis found"}

        with self.assertRaises(sink.SinkError):
            sink.report(
                missing, REPO, SHA, "refs/heads/main", "x[bot]", [], {}, "n", "url"
            )

    def test_publish_requires_the_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            (tmp / "sarif").mkdir()
            (tmp / "sarif" / "python.sarif").write_text(
                json.dumps(l5a_document(TRACKED))
            )
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as end:
                self.run_publish(tmp, [])
            self.assertEqual(2, end.exception.code)

    def test_publish_fails_when_the_workspace_is_not_a_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            (tmp / "sarif").mkdir()
            (tmp / "sarif" / "python.sarif").write_text(
                json.dumps(l5a_document(TRACKED))
            )
            (tmp / "plain").mkdir()
            with mock.patch.dict("os.environ", {"GIT_CEILING_DIRECTORIES": str(tmp)}):
                code, github = self.run_publish(
                    tmp, ["--workspace", str(tmp / "plain")]
                )
            self.assertEqual(2, code, "no tracked list: cannot conclude")
            self.assertEqual([], github.made("POST", "/code-scanning/sarifs"))


class L5aReportCommandTests(unittest.TestCase):
    def report_args(self, tmp: Path, dropped: Path) -> list[str]:
        git_checkout(tmp)
        bundles = tmp / "bundles"
        bundles.mkdir()
        (bundles / "python.json").write_text(json.dumps({"findings": []}))
        return [
            "report",
            "--repository",
            REPO,
            "--commit",
            SHA,
            "--creator",
            CREATOR,
            "--ledger",
            str(ledger_file(str(tmp))),
            "--bundle-dir",
            str(bundles),
            "--python-project",
            "false",
            "--pip-audit-outcome",
            "",
            "--pip-audit-packages",
            "",
            "--pip-audit-report",
            str(tmp / "pip-audit.json"),
            "--lock-dir",
            str(tmp),
            "--dropped-file",
            str(dropped),
        ]

    def run_report(self, args: list[str]) -> tuple[int, FakeGitHub]:
        github = FakeGitHub()
        github.alerts = [alert(1)]
        with (
            mock.patch.dict("os.environ", {sink.TOKEN_ENV: "t"}),
            mock.patch.object(
                sink.nightly_apply, "http_transport", return_value=github
            ),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            return sink.main(args), github

    def test_report_states_the_published_counts(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            dropped = tmp / "dropped.json"
            dropped.write_text(json.dumps({"python": 469, "bandit": 0}))
            code, github = self.run_report(self.report_args(tmp, dropped))
            self.assertEqual(0, code, "a first night sets the baseline")
            [created] = github.rolling_opened()
            lines = created["body"].splitlines()
            self.assertTrue(
                [line for line in lines if "`python`" in line and "469" in line]
            )
            self.assertFalse([line for line in lines if "`bandit`" in line])

    def test_report_refuses_an_unreadable_or_malformed_count_file(self) -> None:
        for content in (None, "not json", '["python"]', '{"python": -1}'):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as name:
                tmp = Path(name)
                dropped = tmp / "dropped.json"
                if content is not None:
                    dropped.write_text(content)
                code, github = self.run_report(self.report_args(tmp, dropped))
                self.assertEqual(2, code)
                self.assertEqual([], github.made("POST", "/issues"))


class L5aWorkflowWiringTests(unittest.TestCase):
    def test_publish_and_report_share_the_count_file_and_the_checkout(self) -> None:
        import yaml  # noqa: PLC0415

        workflow = yaml.safe_load((ROOT / sink.WORKFLOW).read_text(encoding="utf-8"))
        steps = workflow["jobs"]["sink"]["steps"]
        [publish] = [s for s in steps if s.get("id") == "upload_sarif"]
        [report] = [s for s in steps if 'nightly_sink.py" report' in s.get("run", "")]
        count_file = '--dropped-file "${RUNNER_TEMP}/nightly-dropped.json"'
        self.assertIn(count_file, publish["run"])
        self.assertIn(count_file, report["run"])
        self.assertIn('--workspace "${GITHUB_WORKSPACE}"', publish["run"])


class LaneGitHub(FakeGitHub):
    """FakeGitHub plus code scanning's default-setup and alert-by-number reads.

    ``categories`` serves ``GET .../code-scanning/alerts/<n>`` for an alert no
    longer open (the old-snapshot migration reads its category back).
    """

    def __init__(self) -> None:
        super().__init__()
        self.default_setup: tuple[int, Any] = (404, None)
        self.categories: dict[int, str] = {}

    def __call__(self, method: str, path: str, body: Any) -> tuple[int, Any]:
        base = f"/repos/{REPO}"
        if method == "GET" and path == f"{base}/code-scanning/default-setup":
            self.calls.append((method, path, body))
            return self.default_setup
        prefix = f"{base}/code-scanning/alerts/"
        if method == "GET" and path.startswith(prefix) and "?" not in path:
            self.calls.append((method, path, body))
            number = int(path[len(prefix) :])
            if number not in self.categories:
                return 404, None
            return 200, alert(number, self.categories[number])
        return super().__call__(method, path, body)


def snapshot_body(alerts: list[int], categories: dict[str, list[int]] | None) -> str:
    snapshot: dict[str, Any] = {
        "schema": sink.SNAPSHOT_SCHEMA,
        "night": "2026-12-01",
        "commit": SHA,
        "alerts": alerts,
    }
    if categories is not None:
        snapshot["categories"] = categories
    return f"{sink.ISSUE_MARKER}\n<!-- l9-nightly-snapshot {json.dumps(snapshot)} -->\n"


class SinkRatchetToolClassTests(unittest.TestCase):
    """SINK-RATCHET-TOOL-CLASSES + SINK-CODEQL-DEFAULT-SETUP (ci-core-analyze-01).

    Spec: docs/campaigns/ci-core-analyze-01/lanes/SINK-RATCHET-TOOL-CLASSES.md.
    GitHub reads an uploaded ``l9-central/<name>/`` back as the category
    ``l9-central/<name>`` (everything before the id's last slash), so these
    fixtures use that spelling, the one live alerts carry.
    """

    def report(
        self, github: FakeGitHub, uploaded: dict[str, int] | None = None
    ) -> dict[str, Any]:
        return sink.report(
            github,
            REPO,
            SHA,
            "refs/heads/main",
            CREATOR,
            [],
            {},
            "2026-12-02",
            "https://github.com/Quantum-L9/l9-ci-core/actions/runs/46845785547",
            dropped=uploaded,
        )

    def issue(
        self, alerts: list[int], categories: dict[str, list[int]] | None
    ) -> dict[str, Any]:
        return {"number": 7, "body": snapshot_body(alerts, categories)}

    # 1. Every advisory-labelled tool is advisory, from one declared source.

    def test_bandit_and_biome_read_back_without_the_slash_are_advisory(self) -> None:
        alerts = {
            1: {"category": "l9-central/python"},
            2: {"category": "l9-central/bandit"},
            3: {"category": "l9-central/biome"},
            4: {"category": "l9-central/bandit/"},
        }
        self.assertEqual({2, 3, 4}, sink.advisory_alerts(alerts))

    def test_the_advisory_set_is_the_workflows_advisory_steps(self) -> None:
        """ADVISORY_CATEGORIES is the one list; the workflow's labels must agree."""
        workflow = yaml.safe_load((ROOT / sink.WORKFLOW).read_text(encoding="utf-8"))
        labelled = {
            str(step.get("name", "")).lower()
            for job in workflow["jobs"].values()
            for step in job.get("steps", [])
            if "advisory" in str(step.get("name", "")).lower()
        }
        for name in sink.ADVISORY_CATEGORIES:
            self.assertTrue(any(name in label for label in labelled), name)
        for label in labelled:
            self.assertTrue(
                any(name in label for name in sink.ADVISORY_CATEGORIES), label
            )

    def test_advisory_tools_are_labelled_and_counted_apart(self) -> None:
        github = LaneGitHub()
        github.issues = [self.issue([1], {"python": [1]})]
        github.alerts = [alert(1, "l9-central/python")] + [
            alert(n, "l9-central/bandit") for n in range(100, 110)
        ]
        result = self.report(github)
        self.assertEqual(
            ("pass", [1], 10),
            (result["ratchet"], result["open"], len(result["advisory"])),
        )
        body = github.issues[0]["body"]
        self.assertIn(
            "- Advisory tools (reported, never counted): 10 (bandit 10)", body
        )
        self.assertIn(
            "- Semgrep, open in code scanning: **1** (previous night 1)", body
        )

    # 2. A category's first appearance sets its baseline; a real rise fails.

    def test_a_first_night_tool_sets_a_baseline_and_never_fails(self) -> None:
        github = LaneGitHub()
        github.issues = [self.issue([1], {"python": [1]})]
        github.alerts = [alert(1, "l9-central/python")] + [
            alert(n, "l9-central/codeql-python") for n in (20, 21, 22)
        ]
        result = self.report(github)
        self.assertEqual(
            ("pass", ["codeql-python"]), (result["ratchet"], result["baseline"])
        )
        body = github.issues[0]["body"]
        self.assertIn("baseline set codeql-python", body)
        self.assertNotIn("CodeQL, open in code scanning: **0**", body)
        self.assertEqual(
            {"python": [1], "codeql-python": [20, 21, 22]},
            sink.snapshot_of(body)["categories"],
        )
        self.assertEqual([], github.made("POST", "/comments"))

    def test_an_established_tools_rise_still_fails(self) -> None:
        github = LaneGitHub()
        github.issues = [self.issue([1, 20], {"python": [1], "codeql-python": [20]})]
        github.alerts = [alert(1, "l9-central/python")] + [
            alert(n, "l9-central/codeql-python") for n in (20, 21)
        ]
        result = self.report(github)
        self.assertEqual(("fail", []), (result["ratchet"], result["baseline"]))
        [comment] = github.made("POST", "/comments")
        self.assertIn(
            "open CodeQL alerts in `codeql-python` rose from 1 to 2", comment["body"]
        )
        # The last accepted night stays the bar for the risen category only.
        self.assertEqual(
            {"python": [1], "codeql-python": [20]},
            sink.snapshot_of(github.issues[0]["body"])["categories"],
        )

    def test_a_clean_uploaded_tool_is_recorded_and_its_first_alert_is_a_rise(
        self,
    ) -> None:
        github = LaneGitHub()
        github.issues = [self.issue([1], {"python": [1]})]
        github.alerts = [alert(1, "l9-central/python")]
        self.assertEqual(
            "pass", self.report(github, {"python": 0, "gitleaks": 0})["ratchet"]
        )
        self.assertEqual(
            {"python": [1], "gitleaks": []},
            sink.snapshot_of(github.issues[0]["body"])["categories"],
        )
        github.alerts.append(alert(2, "l9-central/gitleaks"))
        self.assertEqual(
            "fail", self.report(github, {"python": 0, "gitleaks": 0})["ratchet"]
        )

    def test_a_semgrep_instance_never_gets_a_first_night(self) -> None:
        github = LaneGitHub()
        github.issues = [self.issue([], {"gitleaks": []})]
        github.alerts = [alert(1, "l9-central/typescript")]
        result = self.report(github)
        self.assertEqual(("fail", []), (result["ratchet"], result["baseline"]))

    # 3. Per-tool headline; "Semgrep, open" is Semgrep's count only.

    def test_the_headline_names_each_tool(self) -> None:
        github = LaneGitHub()
        github.issues = [self.issue([1, 2], {"python": [1], "gitleaks": [2]})]
        github.alerts = [
            alert(1, "l9-central/python"),
            alert(2, "l9-central/gitleaks"),
            alert(3, "l9-central/codeql-actions"),
        ]
        self.report(github)
        body = github.issues[0]["body"]
        self.assertIn(
            "- Semgrep, open in code scanning: **1** (previous night 1)", body
        )
        self.assertIn(
            "- gitleaks, open in code scanning: **1** (previous night 1)", body
        )
        self.assertIn("- CodeQL, open in code scanning: **1**\n", body)
        self.assertIn(
            "- All counted tools, open in code scanning: **3** (previous night 2)", body
        )

    # 4. Nothing gets more lenient; malformed data fails closed.

    def test_a_malformed_category_snapshot_fails_closed(self) -> None:
        for categories in ({"python": "1"}, {"python": [True]}, ["python"]):
            with self.subTest(categories=categories):
                github = LaneGitHub()
                github.issues = [self.issue([1], categories)]  # type: ignore[arg-type]
                github.alerts = [alert(1, "l9-central/python")]
                with self.assertRaises(sink.SinkError):
                    self.report(github)

    def test_an_old_snapshots_semgrep_rise_still_fails(self) -> None:
        github = LaneGitHub()
        github.issues = [self.issue([1, 2], None)]
        github.alerts = [alert(n, "l9-central/python") for n in (1, 2, 3)] + [
            alert(9, "l9-central/codeql-python")
        ]
        result = self.report(github)
        self.assertEqual(
            ("fail", ["codeql-python"]), (result["ratchet"], result["baseline"])
        )

    def test_an_old_snapshots_advisory_alerts_are_not_part_of_the_bar(self) -> None:
        """Codex review on #411: 5 Semgrep + 5 bandit accepted, 8 Semgrep tonight."""
        github = LaneGitHub()
        github.issues = [self.issue(list(range(1, 11)), None)]
        github.alerts = (
            [alert(n, "l9-central/python") for n in range(1, 6)]
            + [alert(n, "l9-central/bandit") for n in range(6, 11)]
            + [alert(n, "l9-central/python") for n in range(11, 14)]
        )
        result = self.report(github)
        self.assertEqual("fail", result["ratchet"])
        self.assertEqual(
            list(range(1, 11)), sink.snapshot_of(github.issues[0]["body"])["alerts"]
        )

    def test_an_unreadable_fixed_alert_fails_the_migration_closed(self) -> None:
        github = LaneGitHub()
        github.issues = [self.issue([1, 2], None)]
        github.alerts = [alert(1, "l9-central/python")]
        with self.assertRaises(sink.SinkError) as raised:
            self.report(github)
        self.assertIn("alert 2", str(raised.exception))

    # Replays of run 46845785547 (shape from the job logs; alert numbers and
    # paths synthetic, no finding content). Before: fail on 35 -> 1246 (CG)
    # and 11 -> 60 (EIE); after: pass, with the first-night notes.

    def test_replay_cursor_governance_2026_12_02(self) -> None:
        github = LaneGitHub()
        github.issues = [self.issue(list(range(1, 36)), None)]
        # 35 accepted (old snapshot): 34 still open, alert 35 fixed since.
        github.categories = {35: "l9-central/gitleaks"}
        github.alerts = (
            [alert(n, "l9-central/python") for n in range(1, 21)]
            + [alert(n, "l9-central/gitleaks") for n in range(21, 35)]
            + [alert(n, "l9-central/bandit") for n in range(1000, 2168)]
            + [alert(n, "l9-central/codeql-python") for n in range(3000, 3030)]
            + [alert(n, "l9-central/codeql-actions") for n in range(3030, 3044)]
        )
        uploaded = {
            name: 0
            for name in (
                "actionlint",
                "bandit",
                "biome",
                "codeql-actions",
                "codeql-javascript",
                "codeql-python",
                "consumer-quantum-l9.cursor-governance",
                "gitleaks",
                "no-bytecode",
                "python",
                "sha-pins",
                "typescript",
            )
        }
        result = self.report(github, uploaded)
        self.assertEqual("pass", result["ratchet"])
        self.assertEqual(1168, len(result["advisory"]))
        self.assertEqual(
            [
                "actionlint",
                "codeql-actions",
                "codeql-javascript",
                "codeql-python",
                "no-bytecode",
                "sha-pins",
            ],
            result["baseline"],
        )
        body = github.issues[0]["body"]
        self.assertIn("baseline set codeql-python: 30 open", body)
        self.assertIn("(bandit 1168)", body)
        self.assertEqual([], github.made("POST", "/comments"))

    def test_replay_enrichment_inference_engine_2026_12_02(self) -> None:
        github = LaneGitHub()
        github.issues = [self.issue(list(range(1, 12)), None)]
        github.categories = {n: "l9-central/python" for n in range(5, 12)}
        github.alerts = (
            [alert(n, "l9-central/python") for n in range(1, 5)]
            + [alert(n, "l9-central/bandit") for n in range(100, 125)]
            + [alert(n, "l9-central/codeql-python") for n in range(200, 231)]
        )
        result = self.report(github)
        self.assertEqual(
            ("pass", ["codeql-python"]), (result["ratchet"], result["baseline"])
        )
        self.assertEqual((25, 35), (len(result["advisory"]), len(result["open"])))

    # SINK-CODEQL-DEFAULT-SETUP.

    def test_default_setup_configured_skips_only_codeql_and_names_it(self) -> None:
        github = LaneGitHub()
        github.default_setup = (200, {"state": "configured"})
        files = {"codeql-python": sarif(), "python": sarif(), "gitleaks": sarif()}
        kept, lines = sink.skip_default_setup_codeql(github, REPO, files)
        self.assertEqual({"python", "gitleaks"}, set(kept))
        self.assertEqual(
            [
                f"NOT_RUN codeql-upload {REPO}: CodeQL default setup is enabled; "
                "advanced-configuration uploads are rejected (owner setting) "
                "(codeql-python)"
            ],
            lines,
        )

    def test_an_unreadable_or_unconfigured_default_setup_skips_nothing(self) -> None:
        files = {"codeql-python": sarif(), "python": sarif()}
        for answer in (
            (404, None),
            (500, {}),
            (200, {"state": "not-configured"}),
            (200, {"state": "?"}),
        ):
            with self.subTest(answer=answer):
                github = LaneGitHub()
                github.default_setup = answer
                kept, lines = sink.skip_default_setup_codeql(github, REPO, files)
                self.assertEqual((set(files), []), (set(kept), lines))

    def test_the_not_run_line_reaches_the_job_summary_and_the_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp, "summary.md")
            with (
                mock.patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(summary)}),
                redirect_stdout(io.StringIO()) as out,
            ):
                sink._summarise(["NOT_RUN codeql-upload x: y"])
            self.assertIn(
                "NOT_RUN codeql-upload x: y", summary.read_text(encoding="utf-8")
            )
            self.assertIn("NOT_RUN codeql-upload x: y", out.getvalue())
        github = LaneGitHub()
        github.default_setup = (200, {"state": "configured"})
        github.alerts = [alert(1, "l9-central/python")]
        self.report(github)
        self.assertIn(
            f"- NOT_RUN codeql-upload {REPO}: CodeQL default setup is enabled",
            github.issues[0]["body"],
        )


# --- Audit of PR #418 (NIGHTLY-RETIRE-FIX): the sink's own CodeQL categories.
# The nightly CodeQL check uploads as `l9-central/codeql-<language>/`
# (publish -> categorised(sarif, name)), so its alerts read back as
# `l9-central/codeql-<language>`. On a night CodeQL's analysis fails, the
# projection step is skipped and no codeql-*.sarif is published, while the
# repository's default setup is not "configured" (so not_run is empty). The
# spec says codeql-* categories are never retired: an empty CodeQL analysis
# would close every open CodeQL alert and report it Fixed. Auditor-authored.
class AuditCodeqlCategoriesAreNeverRetiredTests(unittest.TestCase):
    def tonight_without_codeql(self) -> dict[str, Any]:
        return RetireTests().tonight()

    def test_the_sinks_own_codeql_category_is_never_retired(self) -> None:
        for category in ("l9-central/codeql-python", "l9-central/codeql-python/"):
            with self.subTest(category=category):
                alerts = {
                    1: {"category": category, "tool": "CodeQL"},
                    2: {"category": "l9-central/rust", "tool": "Semgrep"},
                }
                retire = sink.retired(
                    alerts, self.tonight_without_codeql(), intended={"python"}
                )
                self.assertNotIn("codeql-python", retire)
                self.assertIn("rust", retire)  # the fix itself still works


class PolicyClassificationTests(unittest.TestCase):
    """CICV-A3: a Semgrep alert is advisory by its own finding's classification.

    Core's finding policy (resolve-governance ``semgrep-policy.yaml``, v4)
    classifies by provider rule: the SDK baseline broad-except rule is
    advisory, every unlisted rule blocking. The SDK writes that classification
    into each instance bundle (``classifications``). The sink judged only by
    category, so the advisory broad-except findings of a widened detector
    (l9-ci-sdk#178) counted as a blocking rise (CIR-L14). GitHub reads an
    uploaded ``l9-central/<name>/`` back without the slash; fixtures use both.
    """

    BROAD = "l9_ci.rulesets.semgrep.python.l9.baseline.python.broad-except"

    def bundle(self, *rows: tuple[int, str, str | None]) -> dict[str, Any]:
        """One python bundle: (line, provider rule, mode or None) per finding."""
        findings, classifications = [], []
        for index, (line, rule, mode) in enumerate(rows):
            ident = f"f{index}"
            findings.append({**finding(line, rule=rule), "finding_id": ident})
            if mode is not None:
                classifications.append({"finding_id": ident, "mode": mode})
        return {"python": {"findings": findings, "classifications": classifications}}

    def alerts(self, *rows: tuple[int, str]) -> dict[int, dict[str, str]]:
        return {
            line: sink._alert_record(alert(line, "l9-central/python", rule))
            for line, rule in rows
        }

    def test_an_advisory_rule_is_listed_and_never_counted(self) -> None:
        bundles = self.bundle((1, self.BROAD, "advisory"), (2, "blocker", "blocking"))
        alerts = self.alerts((1, self.BROAD), (2, "blocker"))
        self.assertEqual({1}, sink.advisory_alerts(alerts, bundles))

    def test_a_category_is_never_advisory_as_a_whole(self) -> None:
        bundles = self.bundle((1, self.BROAD, "advisory"))
        alerts = self.alerts((1, self.BROAD), (2, "blocker"))
        self.assertEqual({1}, sink.advisory_alerts(alerts, bundles))
        self.assertEqual(set(), sink.advisory_alerts(alerts))

    def test_a_mandatory_finding_still_blocks_beside_advisory_ones(self) -> None:
        previous = {"schema": sink.SNAPSHOT_SCHEMA, "alerts": [2],
                    "categories": {"python": [2]}}  # fmt: skip
        rows = [(n, self.BROAD, "advisory") for n in range(10, 30)]
        bundles = self.bundle(
            (2, "blocker", "blocking"), (3, "blocker", "blocking"), *rows
        )
        alerts = self.alerts(
            (2, "blocker"), (3, "blocker"), *[(n, self.BROAD) for n in range(10, 30)]
        )
        verdict = sink.judge(
            previous, alerts, {}, sink.advisory_alerts(alerts, bundles)
        )
        self.assertEqual(("fail", [2, 3]), (verdict["ratchet"], verdict["open"]))
        self.assertEqual(list(range(10, 30)), verdict["advisory"])

    def test_advisory_findings_alone_never_raise_the_ratchet(self) -> None:
        previous = {"schema": sink.SNAPSHOT_SCHEMA, "alerts": [2],
                    "categories": {"python": [2]}}  # fmt: skip
        rows = [(n, self.BROAD, "advisory") for n in range(10, 30)]
        bundles = self.bundle((2, "blocker", "blocking"), *rows)
        alerts = self.alerts((2, "blocker"), *[(n, self.BROAD) for n in range(10, 30)])
        verdict = sink.judge(
            previous, alerts, {}, sink.advisory_alerts(alerts, bundles)
        )
        self.assertEqual(("pass", [2]), (verdict["ratchet"], verdict["open"]))
        rendered = sink.render(REPO, SHA, [], alerts, verdict, "2026-12-14", "")
        self.assertIn(
            "- Advisory tools (reported, never counted): 20 (python 20)", rendered
        )
        self.assertIn("### Advisory (not counted)", rendered)

    def test_a_new_blocking_alert_cannot_hide_behind_a_newly_advisory_one(self) -> None:
        """The held baseline drops alerts now advisory (Codex review, #577)."""
        previous = {"schema": sink.SNAPSHOT_SCHEMA, "alerts": [1, 2],
                    "categories": {"python": [1, 2]}}  # fmt: skip
        bundles = self.bundle((1, self.BROAD, "advisory"), (2, "b", "blocking"),
                              (3, "c", "blocking"))  # fmt: skip
        alerts = self.alerts((1, self.BROAD), (2, "b"), (3, "c"))
        verdict = sink.judge(
            previous, alerts, {}, sink.advisory_alerts(alerts, bundles)
        )
        self.assertEqual(("fail", [2, 3]), (verdict["ratchet"], verdict["open"]))
        self.assertEqual([2], verdict["accepted_categories"]["python"])

    def test_unknown_or_unresolved_classification_is_counted(self) -> None:
        bundles = self.bundle(
            (1, self.BROAD, None), (2, "x", "unresolved"), (3, "y", "bogus")
        )
        alerts = self.alerts(
            (1, self.BROAD), (2, "x"), (3, "y"), (4, "not-in-any-bundle")
        )
        self.assertEqual(set(), sink.advisory_alerts(alerts, bundles))

    def test_a_location_with_any_blocking_finding_is_counted(self) -> None:
        bundles = self.bundle((1, "r", "advisory"), (1, "r", "blocking"))
        self.assertEqual(set(), sink.advisory_alerts(self.alerts((1, "r")), bundles))

    def test_both_category_spellings_classify_alike(self) -> None:
        bundles = self.bundle((1, self.BROAD, "advisory"))
        for category in ("l9-central/python", "l9-central/python/"):
            with self.subTest(category=category):
                alerts = {1: sink._alert_record(alert(1, category, self.BROAD))}
                self.assertEqual({1}, sink.advisory_alerts(alerts, bundles))

    def test_old_and_new_broad_except_ids_share_one_policy_mode(self) -> None:
        policy = yaml.safe_load(
            (ROOT / ".github/actions/resolve-governance/semgrep-policy.yaml").read_text(
                encoding="utf-8"
            )
        )
        old = "l9.runtime.sdk.source." + self.BROAD
        self.assertEqual(policy["rules"][old], policy["rules"][self.BROAD])
        self.assertEqual("advisory", policy["rules"][self.BROAD]["mode"])
        self.assertEqual("blocking", policy["defaults"]["mode"])

    def test_a_clean_category_with_advisory_alerts_is_still_recorded(self) -> None:
        bundles = self.bundle((1, self.BROAD, "advisory"))
        alerts = self.alerts((1, self.BROAD))
        verdict = sink.judge(None, alerts, {}, sink.advisory_alerts(alerts, bundles),
                             uploaded=frozenset({"python"}))  # fmt: skip
        self.assertEqual({"python": []}, verdict["accepted_categories"])

    def test_report_reads_the_bundles_classifications(self) -> None:
        github = FakeGitHub()
        github.alerts = [
            alert(1, "l9-central/python", self.BROAD),
            alert(2, "l9-central/python", "b"),
        ]
        bundles = self.bundle((1, self.BROAD, "advisory"), (2, "b", "blocking"))
        result = sink.report(github, REPO, SHA, "refs/heads/main", CREATOR, [], bundles,
                             "2026-12-14", "https://example.invalid/run")  # fmt: skip
        self.assertEqual(([2], [1]), (result["open"], result["advisory"]))

    def test_a_waiver_matches_the_slashless_category(self) -> None:
        github = FakeGitHub()
        github.alerts = [alert(2, "l9-central/python")]
        bundles = {"python": {"findings": [finding(2)]}}
        result = sink.report(github, REPO, SHA, "refs/heads/main", CREATOR, [waiver()],
                             bundles, "2026-11-21", "https://example.invalid/run")  # fmt: skip
        self.assertEqual(({2: "w-1"}, []), (result["waived"], result["open"]))


class ScannerSegmentTests(unittest.TestCase):
    """P0 C.3: the night reads each check from org-ci's `scanners` job."""

    def setUp(self) -> None:
        self.org_ci = (ROOT / ".github/workflows/org-ci.yml").read_text("utf-8")

    def test_unguard_restores_each_original_gate(self) -> None:
        text = (
            "      - name: a\n        if: ${{ !cancelled() }}\n        run: x\n"
            "      - name: b\n"
            "        if: ${{ !cancelled() && (steps.s.outputs.applies == 'true') }}\n"
            "      - name: c\n        if: >-\n          !cancelled() &&\n"
            "          steps.s.outputs.applies == 'true'\n"
        )
        self.assertEqual(
            "      - name: a\n        run: x\n"
            "      - name: b\n        if: steps.s.outputs.applies == 'true'\n"
            "      - name: c\n        if: >-\n"
            "          steps.s.outputs.applies == 'true'\n",
            sink.unguard(text),
        )

    def test_every_scanner_is_one_segment_and_the_sidecar_is_none(self) -> None:
        for scanner in (
            "gitleaks",
            "pip-audit",
            "no-bytecode",
            "sha-pins",
            "actionlint",
            "biome",
        ):
            with self.subTest(scanner=scanner):
                workflow = yaml.safe_load(sink.scanner_workflow(self.org_ci, scanner))
                (job,) = workflow["jobs"].values()
                ids = {s.get("id") for s in job["steps"]}
                self.assertNotIn("scanner_verdicts", ids)
                self.assertNotIn("pr_class", ids)
                for step in job["steps"]:
                    self.assertNotIn("!cancelled()", str(step.get("if", "")))
        with self.assertRaises(sink.SinkError):
            sink.scanner_workflow(self.org_ci, "npm-audit")

    def test_npm_audit_runs_nightly_opt_in_and_off(self) -> None:
        sink_steps = yaml.safe_load(
            (ROOT / ".github/workflows/nightly-sink.yml").read_text("utf-8")
        )["jobs"]["sink"]["steps"]
        [audit] = [s for s in sink_steps if s.get("id") == "npm_audit"]
        self.assertEqual("${{ !cancelled() }}", own_if(audit))
        self.assertEqual("false", audit["env"]["L9_NPM_AUDIT"])
        self.assertIn("npm audit --audit-level=high", audit["run"])


def git_checkout(root: Path, *tracked: str) -> Path:
    """A git checkout at ``root`` tracking ``tracked`` (which must exist)."""
    root.mkdir(parents=True, exist_ok=True)
    env = {
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "PATH": os.environ.get("PATH", ""),
    }
    subprocess.run(["git", "init", "-q"], cwd=root, env=env, check=True)
    if tracked:
        subprocess.run(["git", "add", *tracked], cwd=root, env=env, check=True)
    return root


class RatchetIdentityTests(unittest.TestCase):
    """CICV-M108: a finding that only moved is not a rise.

    Sink run 49501813453 failed l9-graphiti-memory: l9-graphiti-memory#361 moved
    an unchanged broad-except in ``adapters/postgres_store.py`` from line 1085
    to 1083, the SDK fingerprint (which hashes the lines) changed, code
    scanning raised it as another alert, and the alert-number ratchet counted
    it. A bundle category is now counted by line-independent identities: rule,
    path, the normalized source of the span, and an occurrence index.
    """

    PATH = "src/l9_graphite_memory/adapters/postgres_store.py"
    RULE = "L9-PYTHON-BROAD-EXCEPT"
    BODY = [
        "        try:",
        "            self._flush()",
        "        except Exception:",
        "            pass",
    ]

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def checkout(self, *blocks: tuple[int, list[str]]) -> None:
        """The scanned file: each (first line, lines) block placed there."""
        last = max(start + len(lines) - 1 for start, lines in blocks)
        text = [f"x_{n} = {n}" for n in range(1, last + 1)]
        for start, lines in blocks:
            text[start - 1 : start - 1 + len(lines)] = lines
        target = self.root / self.PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(text) + "\n", encoding="utf-8")

    def bundle(self, *spans: tuple[int, int, str]) -> dict[str, Any]:
        """A python bundle: (start, end, mode) per finding of the one rule."""
        findings, classifications = [], []
        for index, (start, end, mode) in enumerate(spans):
            findings.append({
                "finding_id": f"f{index}",
                "provider_id": "semgrep",
                "provider_rule_id": "l9_ci.rulesets.semgrep.python.broad-except",
                "canonical_rule_id": self.RULE,
                # Like the SDK's: it moves with the line.
                "fingerprint": f"{start:064d}",
                "locations": [{"normalized_path": self.PATH,
                               "start_line": start, "end_line": end}],
            })  # fmt: skip
            classifications.append({"finding_id": f"f{index}", "mode": mode})
        return {"python": {"findings": findings, "classifications": classifications}}

    def alerts(self, *rows: tuple[int, int]) -> dict[int, dict[str, str]]:
        """(alert number, line) per open alert of the rule in the file."""
        return {
            number: {"category": "l9-central/python", "tool": "Semgrep",
                     "line": str(line), "rule": self.RULE, "severity": "note",
                     "path": self.PATH, "url": ""}
            for number, line in rows
        }  # fmt: skip

    def night(
        self,
        previous: dict[str, Any] | None,
        bundles: dict[str, Any],
        alerts: dict[int, dict[str, str]],
        ledger: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """One night judged as ``report`` judges it (without the issue)."""
        advisory = sink.advisory_alerts(alerts, bundles)
        identities = sink.finding_identities(bundles, ledger or [], self.root)
        for name, extra in sink.alert_identities(alerts, bundles, advisory).items():
            identities[name] = sorted(identities.get(name, []) + extra)
        return sink.judge(
            previous,
            alerts,
            {},
            advisory,
            uploaded=frozenset({"python"}),
            identities=identities,
        )

    @staticmethod
    def snapshot(verdict: dict[str, Any]) -> dict[str, Any]:
        line = sink._snapshot_line("2026-12-14", SHA, verdict)
        found = sink.snapshot_of(line)
        assert found is not None
        return found

    def baseline(self) -> dict[str, Any]:
        """Night one: the broad-except at 1085, raised as alert 151."""
        self.checkout((1085, self.BODY))
        first = self.night(None, self.bundle((1085, 1088, "blocking")),
                           self.alerts((151, 1085)))  # fmt: skip
        self.assertEqual("pass", first["ratchet"])
        return self.snapshot(first)

    def test_a_pure_line_shift_is_not_new(self) -> None:
        previous = self.baseline()
        # Night two: two lines above it removed, the code unchanged at 1083;
        # code scanning raises it as a new alert while the old one is open.
        self.checkout((1083, self.BODY))
        bundles = self.bundle((1083, 1086, "blocking"))
        alerts = self.alerts((151, 1085), (160, 1083))
        verdict = self.night(previous, bundles, alerts)
        self.assertEqual("pass", verdict["ratchet"])
        self.assertEqual([], verdict["categories"]["python"]["new_identities"])
        self.assertEqual(1, verdict["categories"]["python"]["counted"])
        self.assertEqual(previous["identities"], self.snapshot(verdict)["identities"])
        # The alert-number ratchet alone counted the moved code as a rise.
        by_number = sink.judge(previous, alerts, {}, set(),
                               uploaded=frozenset({"python"}))  # fmt: skip
        self.assertEqual("fail", by_number["ratchet"])

    def test_a_new_instance_of_the_same_rule_in_the_same_file_is_new(self) -> None:
        previous = self.baseline()
        self.checkout((1085, self.BODY), (1200, self.BODY))
        bundles = self.bundle((1085, 1088, "blocking"), (1200, 1203, "blocking"))
        verdict = self.night(previous, bundles, self.alerts((151, 1085), (170, 1200)))
        self.assertEqual("fail", verdict["ratchet"])
        self.assertEqual(1, len(verdict["categories"]["python"]["new_identities"]))
        self.assertEqual(previous["identities"], self.snapshot(verdict)["identities"])

    def test_a_changed_snippet_at_the_same_line_is_new(self) -> None:
        previous = self.baseline()
        changed = [*self.BODY[:3], "            log.warning('flush failed')"]
        self.checkout((1085, changed))
        verdict = self.night(previous, self.bundle((1085, 1088, "blocking")),
                             self.alerts((151, 1085)))  # fmt: skip
        new = verdict["categories"]["python"]["new_identities"]
        self.assertEqual(1, len(new))
        self.assertNotIn(new[0], previous["identities"]["python"])

    def test_a_snapshot_before_identities_is_compared_once_by_its_count(self) -> None:
        self.checkout((1083, self.BODY))
        previous = {"schema": sink.SNAPSHOT_SCHEMA, "alerts": [112, 159],
                    "categories": {"python": [112, 159]}}  # fmt: skip
        verdict = self.night(previous, self.bundle((1083, 1086, "blocking")),
                             self.alerts((151, 1083), (112, 7), (159, 9)))  # fmt: skip
        self.assertEqual("pass", verdict["ratchet"])
        self.assertEqual(2, verdict["categories"]["python"]["previous"])
        self.assertEqual(1, len(self.snapshot(verdict)["identities"]["python"]))

    def test_a_rise_against_the_old_count_still_fails_the_migration(self) -> None:
        self.checkout((10, self.BODY), (20, self.BODY))
        previous = {"schema": sink.SNAPSHOT_SCHEMA, "alerts": [1],
                    "categories": {"python": [1]}}  # fmt: skip
        verdict = self.night(
            previous,
            self.bundle((10, 13, "blocking"), (20, 23, "blocking")),
            self.alerts((1, 10), (2, 20)),
        )
        self.assertEqual("fail", verdict["ratchet"])
        # The rise keeps the old count as the bar: no identities are recorded.
        self.assertNotIn("python", self.snapshot(verdict).get("identities", {}))

    def test_an_unreadable_span_never_passes_as_unchanged(self) -> None:
        previous = self.baseline()
        (self.root / self.PATH).unlink()
        verdict = self.night(previous, self.bundle((1083, 1086, "blocking")),
                             self.alerts((160, 1083)))  # fmt: skip
        [identity] = sink.finding_identities(
            self.bundle((1083, 1086, "blocking")), [], self.root
        )["python"]
        self.assertTrue(identity.startswith(sink.IDENTITY_UNRESOLVED))
        self.assertEqual([identity], verdict["categories"]["python"]["new_identities"])

    def test_advisory_and_waived_findings_have_no_identity(self) -> None:
        self.checkout((10, self.BODY), (20, self.BODY))
        bundles = self.bundle((10, 13, "advisory"), (20, 23, "blocking"))
        entry = {**waiver(rule="l9_ci.rulesets.semgrep.python.broad-except",
                          fingerprint=f"{20:064d}"),
                 "scope": {"repository": REPO, "provider_id": "semgrep",
                           "provider_rule_id":
                               "l9_ci.rulesets.semgrep.python.broad-except",
                           "path": self.PATH}}  # fmt: skip
        self.assertEqual(
            {"python": []}, sink.finding_identities(bundles, [entry], self.root)
        )

    def test_a_malformed_identity_snapshot_fails_closed(self) -> None:
        previous = {"schema": sink.SNAPSHOT_SCHEMA, "alerts": [],
                    "categories": {"python": []}, "identities": {"python": [1]}}  # fmt: skip
        self.checkout((10, self.BODY))
        alerts = self.alerts((1, 10))
        identities = sink.finding_identities(
            self.bundle((10, 13, "blocking")), [], self.root
        )
        with self.assertRaises(sink.SinkError):
            sink.judge(previous, alerts, {}, set(), identities=identities)

    def test_a_span_outside_the_checkout_is_not_read(self) -> None:
        bundles = {"python": {"findings": [{
            "finding_id": "f0", "provider_id": "semgrep", "provider_rule_id": "r",
            "fingerprint": "0" * 64,
            "locations": [{"normalized_path": "../outside.py",
                           "start_line": 1, "end_line": 1}]}]}}  # fmt: skip
        (self.root.parent / "outside.py").write_text("x = 1\n", encoding="utf-8")
        self.addCleanup((self.root.parent / "outside.py").unlink)
        [identity] = sink.finding_identities(bundles, [], self.root)["python"]
        self.assertTrue(identity.startswith(sink.IDENTITY_UNRESOLVED))

    def test_report_judges_by_identity_given_the_checkout(self) -> None:
        previous = self.baseline()
        self.checkout((1083, self.BODY))
        git_checkout(self.root, self.PATH)
        snapshot = sink._snapshot_line("2026-12-14", SHA, {
            "accepted": [151], "accepted_categories": {"python": [151]},
            "accepted_identities": previous["identities"]})  # fmt: skip

        def github() -> FakeGitHub:
            fake = FakeGitHub()
            fake.issues = [{"number": 9, "user": {"login": CREATOR},
                            "title": sink.ISSUE_TITLE, "state": "open",
                            "body": f"{sink.ISSUE_MARKER}\n{snapshot}"}]  # fmt: skip
            fake.alerts = [
                {**alert(number, "l9-central/python", self.RULE),
                 "most_recent_instance": {"category": "l9-central/python",
                                          "location": {"path": self.PATH,
                                                       "start_line": line}}}
                for number, line in ((151, 1085), (160, 1083))
            ]  # fmt: skip
            return fake

        rest = (REPO, SHA, "refs/heads/main", CREATOR, [],
                self.bundle((1083, 1086, "blocking")), "2026-12-15", "")  # fmt: skip
        by_identity = sink.report(github(), *rest, source_root=self.root)
        self.assertEqual("pass", by_identity["ratchet"])
        self.assertEqual(1, by_identity["categories"]["python"]["previous"])
        self.assertEqual("fail", sink.report(github(), *rest)["ratchet"])

    def test_an_alert_no_finding_explains_is_still_counted(self) -> None:
        previous = self.baseline()
        self.checkout((1085, self.BODY))
        alerts = self.alerts((151, 1085))
        alerts[180] = {**alerts[151], "rule": "SOME-OTHER-RULE", "line": "7"}
        verdict = self.night(previous, self.bundle((1085, 1088, "blocking")), alerts)
        self.assertEqual("fail", verdict["ratchet"])
        self.assertEqual(
            [f"{sink.IDENTITY_ALERT}180"],
            verdict["categories"]["python"]["new_identities"],
        )

    def test_an_untracked_finding_is_not_the_consumers(self) -> None:
        self.checkout((10, self.BODY))
        bundles = self.bundle((10, 13, "blocking"))
        self.assertEqual(
            {"python": []},
            sink.finding_identities(bundles, [], self.root, frozenset({"README.md"})),
        )
        self.assertEqual(
            1,
            len(
                sink.finding_identities(bundles, [], self.root, frozenset({self.PATH}))[
                    "python"
                ]
            ),
        )


class SinkReuseShadowTests(unittest.TestCase):
    """P2 L-G: what an unchanged revision would not need rescanned, on record."""

    RUN = 51014977326
    SLUG = "quantum-l9-example"
    CORE = "repos/Quantum-L9/l9-ci-core"

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.workspace = self.temp / "scanned"
        (self.workspace / "src").mkdir(parents=True)
        (self.workspace / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        for args in (("init", "-q"), ("add", "src/a.py")):
            subprocess.run(["git", *args], cwd=self.workspace, check=True)
        self.sarif = self.temp / "nightly-sarif"
        self.sarif.mkdir()
        self.core = self.temp / "core"
        self.workflow((ROOT / sink.WORKFLOW).read_text(encoding="utf-8"))
        self.write("codeql-python", ("py/a", "src/a.py", 3))
        self.write("bandit", ("B404", "src/a.py", 1))
        self.write("gitleaks", ("generic-api-key", "src/a.py", 1))
        self.env = {
            "ImageOS": "ubuntu24",
            "ImageVersion": "20261129.29.1",
            "SCAN_REPOSITORY": REPO,
            "SCAN_REVISION": SHA,
            "SCAN_SLUG": self.SLUG,
            "GITHUB_RUN_ID": "9",
            "GITHUB_REPOSITORY": sink_reuse.CORE,
        }
        self.runs: list[dict[str, Any]] = []
        self.run_: dict[str, Any] = {
            "id": self.RUN,
            "run_attempt": 1,
            "event": "schedule",
            "path": ".github/workflows/nightly-sink.yml",
            "created_at": "2026-12-22T08:50:20Z",
            "head_branch": "main",
        }

    def workflow(self, text: str) -> None:
        path = self.core / sink.WORKFLOW
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def write(self, name: str, *results: tuple[str, str, int]) -> None:
        rows = []
        for rule, uri, line in results:
            place = {"artifactLocation": {"uri": uri}, "region": {"startLine": line}}
            rows.append({"ruleId": rule, "locations": [{"physicalLocation": place}]})
        body = {"version": "2.1.0", "runs": [{"results": rows}]}
        (self.sarif / f"{name}.sarif").write_text(json.dumps(body), encoding="utf-8")

    def key(self, **env: str) -> dict[str, Any]:
        found: dict[str, Any] = sink_reuse.build(
            {**self.env, **env}, self.core, self.workspace, self.sarif
        )
        return found

    def api(self, *kept: tuple[int, int, Mapping[str, Any] | bytes]) -> mock.Mock:
        """GitHub with ``self.runs`` and the keys ``(run id, attempt, key)`` they
        uploaded; bytes are an artifact that is not a key."""

        artifacts, bodies = [], {}
        for number, (run_id, attempt, key) in enumerate(kept, start=1):
            revision = key["revision"] if isinstance(key, Mapping) else SHA
            name = sink_reuse.artifact_name(revision, attempt, self.SLUG)
            artifacts.append(
                {"id": number, "name": name, "workflow_run": {"id": run_id}}
            )
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr(sink_reuse.KEY_FILE, json.dumps(key, default=str))
            body = key if isinstance(key, bytes) else buffer.getvalue()
            bodies[f"{self.CORE}/actions/artifacts/{number}/zip"] = body

        def answer(path: str) -> Any:
            if path == self.CORE:
                return {"default_branch": "main"}
            if path == (
                f"{self.CORE}/actions/workflows/nightly-sink.yml/runs"
                "?status=completed&per_page=100"
            ):
                return {"workflow_runs": self.runs[:100]}
            prefix, name = path.split("&name=")
            self.assertEqual(f"{self.CORE}/actions/artifacts?per_page=100", prefix)
            return {"artifacts": [a for a in artifacts if a["name"] == name]}

        api = mock.Mock()
        api.json.side_effect = answer
        api.read.side_effect = bodies.__getitem__
        return api

    def compared(self, *kept: tuple[int, int, Mapping[str, Any] | bytes]) -> Any:
        now = datetime(2026, 12, 23, 9, tzinfo=timezone.utc)
        return sink_reuse.compare(self.key(), self.api(*kept), 9, self.SLUG, now)

    def shadow(self, source: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Tonight's comparison with one earlier run whose key is ``source``."""

        self.runs = [self.run_]
        found: dict[str, Any] = self.compared((self.RUN, 1, source or self.key()))[
            "would_reuse"
        ]
        return found

    def test_the_same_revision_scanned_the_same_way_would_be_reused(self) -> None:
        hit = {"run_id": self.RUN, "agrees": True}
        self.assertEqual({"codeql": hit, "bandit": hit}, self.shadow())

    def test_a_scan_that_finds_something_else_is_a_mismatch(self) -> None:
        source = self.key()
        self.write("codeql-python", ("py/a", "src/a.py", 3), ("py/b", "src/a.py", 4))
        shadow = self.shadow(source)
        self.assertFalse(shadow["codeql"]["agrees"])
        self.assertTrue(shadow["bandit"]["agrees"])

    def test_a_language_that_vanished_is_a_mismatch(self) -> None:
        self.write("codeql-actions")
        source = self.key()
        (self.sarif / "codeql-actions.sarif").unlink()
        self.assertFalse(self.shadow(source)["codeql"]["agrees"])

    def test_each_changed_input_rescans(self) -> None:
        for field, value in (
            ("revision", "b" * 40),
            ("repository", "Quantum-L9/Other"),
            ("runner_image", "ubuntu24/20270101.1.0"),
        ):
            with self.subTest(field=field):
                self.assertEqual({}, self.shadow({**self.key(), field: value}))
        source = self.key()
        text = (ROOT / sink.WORKFLOW).read_text(encoding="utf-8")
        self.assertIn('CODEQL_VERSION="', text)
        self.workflow(text.replace('CODEQL_VERSION="', 'CODEQL_VERSION="9', 1))
        self.assertEqual({"bandit"}, set(self.shadow(source)))

    def test_only_a_recent_run_of_the_default_branch_is_a_source(self) -> None:
        for field, value in (
            ("head_branch", "other"),
            ("created_at", "2026-12-15T08:50:20Z"),
            ("created_at", None),
            ("event", "pull_request"),
            ("path", ".github/workflows/other.yml"),
            ("id", 9),
        ):
            with self.subTest(field=field, value=value):
                kept = dict(self.run_)
                self.run_[field] = value
                self.assertEqual({}, self.shadow())
                self.run_ = kept

    def test_the_live_scanners_and_untracked_results_are_left_out(self) -> None:
        self.write("codeql-python", ("py/a", ".l9/runtime/sdk/x.py", 3))
        self.write("python", ("semgrep.rule", "src/a.py", 2))
        scanners = self.key()["scanners"]
        self.assertEqual({"codeql", "bandit", "semgrep"}, set(scanners))
        self.assertEqual(0, scanners["codeql"]["count"])
        for live in ("gitleaks", "pip-audit", "pip_audit"):
            self.assertNotIn(live, sink_reuse.SCANNERS)

    def test_a_core_pin_advance_rescans_what_it_pins_and_no_more(self) -> None:
        text = (ROOT / sink.WORKFLOW).read_text(encoding="utf-8")
        import re  # noqa: PLC0415

        advanced = re.sub(r"(l9-ci-core/\S+@)[0-9a-f]{40}", r"\g<1>" + "9" * 40, text)
        before, after = (sink_reuse.step_blocks(t) for t in (text, advanced))
        moved = {
            name
            for name in sink_reuse.SCANNERS
            if sink_reuse.inputs_digest(before, name)
            != sink_reuse.inputs_digest(after, name)
        }
        self.assertEqual({"semgrep", "biome"}, moved)

    def test_a_missing_step_or_unknown_image_records_nothing(self) -> None:
        with self.assertRaises(sink_reuse.ReuseRefused):
            self.key(ImageVersion="")
        text = (ROOT / sink.WORKFLOW).read_text(encoding="utf-8")
        self.workflow(text.replace("        id: codeql_analyze\n", "", 1))
        with self.assertRaisesRegex(sink_reuse.ReuseRefused, "codeql_analyze"):
            self.key()

    def moved(self, old: str, new: str) -> set[str]:
        """The scanners whose key changes when ``old`` becomes ``new``."""

        text = (ROOT / sink.WORKFLOW).read_text(encoding="utf-8")
        self.assertEqual(1, text.count(old), old)
        before, after = (
            sink_reuse.step_blocks(t) for t in (text, text.replace(old, new))
        )
        return {
            name
            for name in sink_reuse.SCANNERS
            if sink_reuse.inputs_digest(before, name)
            != sink_reuse.inputs_digest(after, name)
        }

    def test_every_step_that_decides_a_finding_is_in_the_key(self) -> None:
        """F-743-1: also the steps with no id, and what a shared one decides."""

        every = set(sink_reuse.SCANNERS)
        for old, new, scanners in (
            ('python-version: "3.12"\n', 'python-version: "3.13"\n', {"bandit"}),
            (
                '"3.12.14"\n\n      - id: semgrep\n',
                '"3.12.99"\n\n      - id: semgrep\n',
                {"semgrep", "codeql"},
            ),
            ("pip-audit==2.9.0", "pip-audit==2.9.1", {"bandit"}),
            ('/head-${language}.sarif" "${RUNNER', '/x.sarif" "${RUNNER', {"codeql"}),
            ('artifact["uri"] = uri[len(root):]', "pass", {"biome"}),
            ("operation: bundle-project-sarif", "operation: other", {"semgrep"}),
            ("git checkout --detach FETCH_HEAD", "git checkout FETCH_HEAD", every),
            ("    timeout-minutes: 90\n", "    env: {A: b}\n", every),
            # What only judges or publishes is in no key.
            ("name: bandit-${{ matrix.slug }}", "name: b-${{ matrix.slug }}", set()),
        ):
            with self.subTest(old=old):
                self.assertEqual(scanners, self.moved(old, new))

    def test_a_step_nobody_placed_is_an_error_not_an_omission(self) -> None:
        text = (ROOT / sink.WORKFLOW).read_text(encoding="utf-8")
        anchor = "      - name: Detect project languages\n"
        self.assertEqual(1, text.count(anchor))
        for step, message in (
            (
                "      - name: Pick a ruleset\n        run: x\n",
                "'Pick a ruleset' is in",
            ),
            ("      - id: rules\n        run: x\n", "'rules' is in no scanner"),
            ("      - run: x\n", "neither an id nor a name"),
        ):
            with (
                self.subTest(step=step),
                self.assertRaisesRegex(sink_reuse.ReuseRefused, message),
            ):
                sink_reuse.step_blocks(text.replace(anchor, step + anchor))
        with self.assertRaisesRegex(sink_reuse.ReuseRefused, "workflow-wide env"):
            sink_reuse.step_blocks("env:\n  A: b\n" + text)
        # A step in both tables would be called harmless and counted at once.
        for steps in sink_reuse.SCANNERS.values():
            self.assertEqual(frozenset(), steps & sink_reuse.OTHER_STEPS)

    def test_every_run_of_the_week_is_checked(self) -> None:
        """F-743-2: runs without this repository's key never hide one that has it."""

        old = {**self.run_, "created_at": "2026-12-16T09:50:20Z"}
        dispatches = [
            {**self.run_, "id": 100 + n, "event": "workflow_dispatch"} for n in range(9)
        ]
        self.runs = [*dispatches, old]
        found = self.compared((self.RUN, 1, self.key()))
        hit = {"run_id": self.RUN, "agrees": True}
        self.assertEqual({"codeql": hit, "bandit": hit}, found["would_reuse"])
        self.assertEqual((10, 1, []), tuple(found[k] for k in self.CHECKED))

    CHECKED = ("runs", "keys_read", "unread")

    def test_a_key_written_at_an_earlier_attempt_is_found(self) -> None:
        """A re-run of failed legs leaves the other legs' keys at attempt 1."""

        self.runs = [{**self.run_, "run_attempt": 3}]
        found = self.compared((self.RUN, 1, self.key()))
        self.assertTrue(found["would_reuse"]["codeql"]["agrees"])
        # The leg's newest key of this revision is the one compared.
        first = self.key()
        self.write("bandit")
        found = self.compared((self.RUN, 1, first), (self.RUN, 2, self.key()))
        self.assertTrue(found["would_reuse"]["bandit"]["agrees"])

    def test_no_equal_scan_is_claimed_only_of_what_was_read(self) -> None:
        self.runs = [self.run_]
        found = self.compared()
        self.assertEqual((1, 0, []), tuple(found[k] for k in self.CHECKED))
        line = sink_reuse.verdict(found, "codeql")
        self.assertIn("0 key(s) read for this revision, from 1 other sink run", line)
        self.assertNotIn("NOT READ", line)

        found = self.compared((self.RUN, 1, b"not a zip"))
        self.assertEqual({}, found["would_reuse"])
        self.assertIn(
            f"NOT READ: the key of run {self.RUN}: the artifact is not a zip",
            sink_reuse.verdict(found, "codeql"),
        )

        # A page that ends inside the 7 days leaves older runs unlisted.
        self.runs = [{**self.run_, "id": 1000 + n} for n in range(100)] + [self.run_]
        found = self.compared((self.RUN, 1, self.key()))
        self.assertEqual({}, found["would_reuse"])
        self.assertIn(
            "NOT READ: runs older than the newest 100",
            sink_reuse.verdict(found, "codeql"),
        )

    def recorded(self, api: mock.Mock) -> tuple[str, str]:
        """What ``main()`` prints and the key file it leaves."""

        checkout = self.core / "tools" / "sink_reuse.py"
        env = {
            **self.env,
            "RUNNER_TEMP": str(self.temp),
            "GITHUB_WORKSPACE": str(self.workspace),
        }
        printed = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(sink_reuse, "__file__", str(checkout)),
            mock.patch.object(sink_reuse.receipt_reuse, "Api", return_value=api),
            redirect_stdout(printed),
        ):
            self.assertEqual(0, sink_reuse.main(["record"]))
        target = self.temp / "l9-sink-scan-key" / sink_reuse.KEY_FILE
        return printed.getvalue(), target.read_text(encoding="utf-8")

    def test_the_record_survives_an_unreadable_history_and_holds_no_finding(
        self,
    ) -> None:
        """F-743-2: the log and the key say the key was kept and nothing compared."""

        api = mock.Mock()
        api.json.side_effect = sink_reuse.ReuseRefused("403")
        printed, text = self.recorded(api)
        self.assertIn("key recorded; not compared: 403", printed)
        self.assertIn("codeql: 1 finding(s); recorded, not compared", printed)
        self.assertNotIn("not recorded", printed)
        self.assertNotIn("no equal scan", printed)
        key = json.loads(text)
        self.assertIn("codeql", key["scanners"])
        self.assertEqual(
            {"rule": sink_reuse.RULE, "compared": False, "reason": "403"},
            key["shadow"],
        )
        self.assertNotIn("src/a.py", text)
        self.assertNotIn("py/a", text)

    def test_a_malformed_history_is_a_failed_comparison(self) -> None:
        for answer in ([], {}, {"default_branch": "main"}, {"workflow_runs": [1]}):
            api = mock.Mock()
            api.json.side_effect = lambda _path, answer=answer: answer
            with self.subTest(answer=answer):
                _printed, text = self.recorded(api)
                self.assertIs(False, json.loads(text)["shadow"]["compared"])

    def test_a_crash_after_the_key_leaves_a_key_that_says_so(self) -> None:
        api = mock.Mock()
        api.json.side_effect = RuntimeError("boom")
        with self.assertRaises(RuntimeError):
            self.recorded(api)
        target = self.temp / "l9-sink-scan-key" / sink_reuse.KEY_FILE
        shadow = json.loads(target.read_text(encoding="utf-8"))["shadow"]
        self.assertEqual("the comparison did not finish", shadow["reason"])

    def test_a_repositorys_own_night_is_compared_with_its_own_nights(self) -> None:
        """AGENTS.md section 113: its keys are in its runs of the calling workflow."""
        repository = "Quantum-L9/a-service"
        self.env["GITHUB_REPOSITORY"] = repository
        self.env["GITHUB_WORKFLOW_REF"] = (
            f"{repository}/.github/workflows/l9-nightly.yml@refs/heads/main"
        )
        api = mock.Mock()
        api.json.side_effect = [{"default_branch": "main"}, {"workflow_runs": []}]
        self.recorded(api)
        paths = [call.args[0] for call in api.json.call_args_list]
        self.assertEqual(f"repos/{repository}", paths[0])
        self.assertTrue(
            paths[1].startswith(
                f"repos/{repository}/actions/workflows/l9-nightly.yml/runs?"
            )
        )

    def test_a_compared_night_is_recorded_with_what_it_read(self) -> None:
        self.runs = [
            {**self.run_, "created_at": datetime.now(timezone.utc).isoformat()}
        ]
        printed, text = self.recorded(self.api((self.RUN, 1, self.key())))
        self.assertIn(f"codeql: 1 finding(s); agrees: run {self.RUN}", printed)
        shadow = json.loads(text)["shadow"]
        self.assertEqual((True, 1), (shadow["compared"], shadow["keys_read"]))


if __name__ == "__main__":
    unittest.main()

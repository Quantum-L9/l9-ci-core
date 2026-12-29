"""Core gitleaks rules reach every repository; repository rules are not copied.

Operator correction (2026-11-21; docs/gitleaks-core-rules.md). The gitleaks
step of org-ci.yml (and of security.yml, the v1 kernel) writes only
``[extend] useDefault = true``, the Core rules from
presets/security/.gitleaks.toml, and the repository's ``[allowlist]`` when it
has one. A repository's ``[[rules]]`` — including the four gitleaks default
ids Enrichment.Inference.Engine still declares — are not copied and do not
fail the job.

These tests run the step's own composer, bind its embedded Core rules to the
preset, and prove each Core rule catches what it was moved in to catch; where
a gitleaks executable is installed they also show the defaults miss it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import tomllib
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
PRESET = ROOT / "presets" / "security" / ".gitleaks.toml"
BEGIN = "# --- Core rules (begin) ---\n"
END = "# --- Core rules (end) ---"


def gitleaks_step(workflow: str, job: str) -> dict[str, Any]:
    steps = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"][
        job
    ]["steps"]
    [found] = [s for s in steps if s.get("name") == "Secret scan (gitleaks)"]
    return found


def heredoc(script: str, tag: str, index: int = 0) -> str:
    bodies = re.findall(rf"<<'{tag}'\n(.*?)\n{tag}\n", script, flags=re.S)
    return bodies[index]


def preset_core_rules() -> str:
    text = PRESET.read_text(encoding="utf-8")
    return text[text.index(BEGIN) + len(BEGIN) : text.index(END)]


def merge_script() -> str:
    return heredoc(gitleaks_step("org-ci.yml", "scanners")["run"], "PY", 0)


#: A stand-in for gitleaks' default rules. The composer reads the file and
#: applies those rules through ``[extend] useDefault``, not by copying ids.
DEFAULTS = textwrap.dedent(
    """\
    [[rules]]
    id = "openai-api-key"
    regex = '''sk-[a-zA-Z0-9]{20}T3BlbkFJ[a-zA-Z0-9]{20}'''

    [[rules]]
    id = "generic-api-key"
    regex = '''x'''

    [[rules]]
    id = "slack-bot-token"
    regex = '''xoxb-'''

    [[rules]]
    id = "private-key"
    regex = '''BEGIN'''
    """
)


class Merge:
    """The step's merge script in a directory with an optional .gitleaks.toml."""

    def __init__(self, repository_config: str | None) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        if repository_config is not None:
            (self.root / ".gitleaks.toml").write_text(
                repository_config, encoding="utf-8"
            )
        (self.root / "defaults.toml").write_text(DEFAULTS, encoding="utf-8")
        (self.root / "core.toml").write_text(preset_core_rules(), encoding="utf-8")
        self.result = subprocess.run(
            [
                "python3",
                "-I",
                "-",
                ".gitleaks.toml",
                "defaults.toml",
                "core.toml",
                "merged.toml",
            ],
            input=merge_script(),
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    @property
    def merged(self) -> dict[str, Any]:
        return tomllib.loads((self.root / "merged.toml").read_text(encoding="utf-8"))

    def rule_ids(self) -> list[str]:
        return [rule["id"] for rule in self.merged.get("rules", [])]

    def close(self) -> None:
        self._tmp.cleanup()


def core_ids() -> list[str]:
    return [rule["id"] for rule in tomllib.loads(preset_core_rules())["rules"]]


#: gitleaks default rules Core narrows (docs/gitleaks-core-rules.md,
#: 2026-12-29). Such an entry is an id and allowlists only: gitleaks merges
#: the allowlists into its own default rule of that id and keeps everything
#: else about it (README of the pinned release, "You can extend a particular
#: rule from the default config").
NARROWED_DEFAULTS = ("github-pat", "generic-api-key")


def core_rules_by_id() -> dict[str, dict[str, Any]]:
    return {rule["id"]: rule for rule in tomllib.loads(preset_core_rules())["rules"]}


def own_rule_ids() -> list[str]:
    """Core's own rules: every entry that is not a narrowed default."""
    return [rule_id for rule_id in core_ids() if rule_id not in NARROWED_DEFAULTS]


class BindingTests(unittest.TestCase):
    def test_every_core_rule_id_is_namespaced(self) -> None:
        ids = core_ids()
        self.assertTrue(own_rule_ids())
        self.assertEqual(len(ids), len(set(ids)))
        for rule_id in own_rule_ids():
            self.assertTrue(rule_id.startswith("l9-"), rule_id)
        self.assertEqual(
            list(NARROWED_DEFAULTS),
            [rule_id for rule_id in ids if not rule_id.startswith("l9-")],
        )

    def test_a_narrowed_default_is_an_id_and_allowlists_and_nothing_else(self) -> None:
        """No regex, entropy, keywords, path or description: those stay gitleaks'."""
        rules = core_rules_by_id()
        for rule_id in NARROWED_DEFAULTS:
            with self.subTest(rule=rule_id):
                self.assertEqual({"id", "allowlists"}, set(rules[rule_id]))
                for allow in rules[rule_id]["allowlists"]:
                    self.assertEqual(
                        {"description", "regexTarget", "regexes"}, set(allow)
                    )
        for rule_id in own_rule_ids():
            with self.subTest(rule=rule_id):
                self.assertIn("regex", rules[rule_id])

    def test_both_workflows_embed_the_presets_core_rules(self) -> None:
        for workflow, job in (("org-ci.yml", "scanners"), ("security.yml", "security")):
            with self.subTest(workflow=workflow):
                script = gitleaks_step(workflow, job)["run"]
                self.assertEqual(
                    preset_core_rules().rstrip("\n"), heredoc(script, "TOML")
                )

    def test_both_workflows_run_the_same_merge(self) -> None:
        self.assertEqual(
            merge_script(),
            heredoc(gitleaks_step("security.yml", "security")["run"], "PY", 0),
        )

    def test_the_default_ids_come_from_the_pinned_release(self) -> None:
        script = gitleaks_step("org-ci.yml", "scanners")["run"]
        self.assertRegex(script, r'GITLEAKS_DEFAULTS_SHA256="[0-9a-f]{64}"')
        self.assertIn(
            "raw.githubusercontent.com/gitleaks/gitleaks/v${GITLEAKS_VERSION}/config/gitleaks.toml",
            script,
        )
        self.assertIn(
            '[ "${actual_defaults}" != "${GITLEAKS_DEFAULTS_SHA256}" ]', script
        )

    def test_the_preset_is_valid_gitleaks_configuration(self) -> None:
        data = tomllib.loads(PRESET.read_text(encoding="utf-8"))
        self.assertEqual({"useDefault": True}, data["extend"])
        self.assertEqual(core_ids(), [rule["id"] for rule in data["rules"]])


class RepositoryRuleTests(unittest.TestCase):
    def test_eie_s_four_default_ids_are_not_copied_and_the_scan_config_is_written(
        self,
    ) -> None:
        config = textwrap.dedent(
            """\
            title = "EIE"

            [[rules]]
            id = "openai-api-key"
            regex = '''sk-[a-zA-Z0-9]{20,}'''

            [[rules]]
            id = "perplexity-api-key"
            regex = '''pplx-[a-zA-Z0-9]{40,}'''

            [[rules]]
            id = "generic-api-key"
            regex = '''x'''

            [[rules]]
            id = "slack-bot-token"
            regex = '''y'''

            [[rules]]
            id = "private-key"
            regex = '''z'''
            """
        )
        merge = Merge(config)
        try:
            self.assertEqual(0, merge.result.returncode, merge.result.stderr)
            self.assertEqual(core_ids(), merge.rule_ids())
            for rule_id in (
                "openai-api-key",
                "slack-bot-token",
                "private-key",
                "perplexity-api-key",
            ):
                self.assertNotIn(rule_id, merge.rule_ids())
            # `generic-api-key` is in the scan config as Core's narrowing of
            # the default (allowlists only); the repository's regex is not.
            [generic] = [
                rule
                for rule in merge.merged["rules"]
                if rule["id"] == "generic-api-key"
            ]
            self.assertEqual(core_rules_by_id()["generic-api-key"], generic)
            self.assertNotIn("regex", generic)
        finally:
            merge.close()

    def test_a_repository_rule_reusing_a_core_rule_id_is_not_copied(self) -> None:
        merge = Merge("[[rules]]\nid = \"l9-openai-api-key\"\nregex = '''sk-x'''\n")
        try:
            self.assertEqual(0, merge.result.returncode, merge.result.stderr)
            self.assertEqual(core_ids(), merge.rule_ids())
        finally:
            merge.close()

    def test_a_rule_defined_twice_is_not_copied(self) -> None:
        merge = Merge(
            "[[rules]]\nid = \"mine\"\nregex = '''a'''\n\n"
            "[[rules]]\nid = \"mine\"\nregex = '''b'''\n"
        )
        try:
            self.assertEqual(0, merge.result.returncode, merge.result.stderr)
            self.assertEqual(core_ids(), merge.rule_ids())
        finally:
            merge.close()


class InjectionTests(unittest.TestCase):
    def test_a_repository_without_a_config_gets_the_defaults_and_core_rules(
        self,
    ) -> None:
        merge = Merge(None)
        try:
            self.assertEqual(0, merge.result.returncode, merge.result.stdout)
            self.assertEqual({"useDefault": True}, merge.merged["extend"])
            self.assertEqual(core_ids(), merge.rule_ids())
        finally:
            merge.close()

    def test_a_repository_allowlist_is_kept_and_its_rules_are_not(self) -> None:
        merge = Merge(
            "[allowlist]\npaths = ['''^docs/''']\n\n"
            "[[rules]]\nid = \"acme-token\"\nregex = '''acme_[0-9]{8}'''\n"
        )
        try:
            self.assertEqual(0, merge.result.returncode, merge.result.stdout)
            self.assertEqual(core_ids(), merge.rule_ids())
            self.assertEqual(["^docs/"], merge.merged["allowlist"]["paths"])
        finally:
            merge.close()

    def test_the_stamped_preset_is_not_doubled(self) -> None:
        merge = Merge(PRESET.read_text(encoding="utf-8"))
        try:
            self.assertEqual(0, merge.result.returncode, merge.result.stdout)
            self.assertEqual(core_ids(), merge.rule_ids())
        finally:
            merge.close()

    def test_an_older_stamped_preset_gains_the_core_rules(self) -> None:
        merge = Merge('title = "old"\n\n[extend]\nuseDefault = true\n')
        try:
            self.assertEqual(0, merge.result.returncode, merge.result.stdout)
            self.assertEqual(core_ids(), merge.rule_ids())
        finally:
            merge.close()

    def test_a_path_extend_is_not_copied(self) -> None:
        merge = Merge('[extend]\npath = "other.toml"\n')
        try:
            self.assertEqual(0, merge.result.returncode, merge.result.stderr)
            self.assertEqual({"useDefault": True}, merge.merged["extend"])
            self.assertEqual(core_ids(), merge.rule_ids())
        finally:
            merge.close()


#: Per Core rule: a value it was moved into Core to catch (synthetic, never a
#: real credential), and where it came from.
SAMPLES = {
    "l9-openai-api-key": "OPENAI = 'sk-" + "Ab3dE6gH9jK2mN5pQ8sT1vW4yZ'",
    "l9-openai-project-key": "OPENAI = 'sk-proj-" + "a1B2c3D4e5" * 9 + "'",
    "l9-api-key-assignment": 'api_key = "' + "abcdefghijklmnopqrstuvwx" + '"',
    "l9-slack-bot-token": "SLACK = 'xoxb-"
    + "12345678901234-12345678901234-"
    + "AbCdEfGhIjKlMnOpQrStUv'",
    "l9-private-key-header": "-----BEGIN RSA " + "PRIVATE KEY-----",
    "l9-jwt": "t = 'eyJ"
    + "hbGciOiJIUz"
    + ".eyJ"
    + "zdWIiOiIxMj"
    + "."
    + "SflKxwRJSMe'",
    "l9-perplexity-api-key": "PPLX = 'pplx-" + "a1B2c3D4e5" * 4 + "'",
    "l9-postgres-url-password": "DSN = 'postgresql://app:"
    + "Zq8wPx2Lk9"
    + "@db.internal/app'",
    "l9-redis-url-password": "URL = 'redis://:"
    + "Zq8wPx2Lk9"
    + "@cache.internal:6379'",
    "l9-neo4j-url-password": "URI = 'neo4j+s://neo4j:"
    + "Zq8wPx2Lk9"
    + "@graph.internal'",
    "l9-neo4j-password-assignment": "NEO4J_PASSWORD = '" + "Zq8wPx2Lk9" + "'",
}


def go_regex(rule: dict[str, Any]) -> re.Pattern[str]:
    pattern = rule["regex"]
    flags = 0
    if pattern.startswith("(?i)"):
        pattern, flags = pattern[4:], re.IGNORECASE
    return re.compile(pattern, flags)


class CoreRuleTests(unittest.TestCase):
    def test_every_core_rule_has_a_sample_it_catches(self) -> None:
        rules = {rule_id: core_rules_by_id()[rule_id] for rule_id in own_rule_ids()}
        self.assertEqual(set(rules), set(SAMPLES))
        for rule_id, sample in SAMPLES.items():
            with self.subTest(rule=rule_id):
                self.assertRegex(sample, go_regex(rules[rule_id]))
                keywords = [k.lower() for k in rules[rule_id].get("keywords", [])]
                self.assertTrue(
                    not keywords or any(k in sample.lower() for k in keywords),
                    "gitleaks only evaluates a rule whose keyword is present",
                )

    def test_gitleaks_finds_each_sample_only_through_its_core_rule(self) -> None:
        """Real gitleaks, where installed: the Core rule fires, the defaults miss.

        Skip condition: no ``gitleaks`` executable on PATH (the step downloads
        its pinned release at run time; a unit test cannot). The regex tests
        above run everywhere.
        """
        executable = shutil.which("gitleaks")
        if executable is None:
            self.skipTest("no gitleaks executable on PATH (see the docstring)")
        for rule_id, sample in SAMPLES.items():
            with self.subTest(rule=rule_id), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "src").mkdir()
                (root / "src" / "settings.py").write_text(
                    sample + "\n", encoding="utf-8"
                )
                found = {}
                for name, config in (
                    ("defaults", "[extend]\nuseDefault = true\n"),
                    ("core", PRESET.read_text(encoding="utf-8")),
                ):
                    (root / f"{name}.toml").write_text(config, encoding="utf-8")
                    report = root / f"{name}.json"
                    subprocess.run(
                        [
                            executable,
                            "dir",
                            "--config",
                            str(root / f"{name}.toml"),
                            "--no-banner",
                            "--report-format",
                            "json",
                            "--report-path",
                            str(report),
                            str(root / "src"),
                        ],
                        capture_output=True,
                        check=False,
                        env={**os.environ, "HOME": tmp},
                    )
                    found[name] = {f["RuleID"] for f in json.loads(report.read_text())}
                self.assertIn(rule_id, found["core"])
                self.assertEqual(
                    set(),
                    found["defaults"],
                    f"{rule_id}: the defaults already catch this sample",
                )


if __name__ == "__main__":
    unittest.main()


#: l9-ci-core#441: the L9 redaction marker in a password slot, and the same slot
#: holding a real, unredacted value.
REDACTED_SAMPLE = "neo4j_password: " + "***REDACTED-BY-L9-" + "E2E***"
#: Indexed through a variable, as the SAMPLES loop does: a subscript whose key
#: names a password reads as sensitive data to CodeQL's clear-text-storage query,
#: and this is a made-up sample written to a temporary directory.
NEO4J_RULE = "l9-neo4j-" + "password-assignment"
UNREDACTED_SAMPLE = SAMPLES[NEO4J_RULE]


class RedactionMarkerTests(unittest.TestCase):
    """The neo4j password rule does not flag the L9 redaction marker (#441)."""

    def rule(self) -> dict[str, Any]:
        return {
            rule["id"]: rule for rule in tomllib.loads(preset_core_rules())["rules"]
        }["l9-neo4j-password-assignment"]

    def allowlisted(self, sample: str) -> bool:
        rule = self.rule()
        match = go_regex(rule).search(sample)
        self.assertIsNotNone(match, "the rule's own regex still matches the slot")
        secret = match.group(rule.get("secretGroup", 0))
        for allow in rule.get("allowlists", []):
            self.assertEqual("secret", allow.get("regexTarget", "secret"))
            if any(re.search(pattern, secret) for pattern in allow.get("regexes", [])):
                return True
        return False

    def test_the_redaction_marker_is_allowlisted(self) -> None:
        self.assertTrue(self.allowlisted(REDACTED_SAMPLE))

    def test_a_real_unredacted_password_is_still_flagged(self) -> None:
        self.assertFalse(self.allowlisted(UNREDACTED_SAMPLE))
        # The marker text inside a real value is not the marker.
        self.assertFalse(
            self.allowlisted(
                "NEO4J_" + "PASSWORD" + " = 'REDACTED-BY-L9-" + "x9Zq8wPx2Lk9'"
            )
        )

    def test_only_the_neo4j_password_rule_and_the_narrowings_carry_an_allowlist(
        self,
    ) -> None:
        rules = tomllib.loads(preset_core_rules())["rules"]
        self.assertEqual(
            ["l9-neo4j-password-assignment", *NARROWED_DEFAULTS],
            [
                rule["id"]
                for rule in rules
                if rule.get("allowlists") or rule.get("allowlist")
            ],
        )

    def test_gitleaks_skips_the_marker_and_flags_a_real_password(self) -> None:
        """Real gitleaks, where installed (same skip condition as above)."""
        executable = shutil.which("gitleaks")
        if executable is None:
            self.skipTest("no gitleaks executable on PATH")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "redacted.yml").write_text(
                REDACTED_SAMPLE + "\n", encoding="utf-8"
            )
            (root / "src" / "settings.py").write_text(
                UNREDACTED_SAMPLE + "\n", encoding="utf-8"
            )
            report = root / "report.json"
            subprocess.run(
                [
                    executable,
                    "dir",
                    "--config",
                    str(PRESET),
                    "--no-banner",
                    "--report-format",
                    "json",
                    "--report-path",
                    str(report),
                    str(root / "src"),
                ],
                capture_output=True,
                check=False,
                env={**os.environ, "HOME": tmp},
            )
            found = {
                (Path(f["File"]).name, f["RuleID"])
                for f in json.loads(report.read_text())
            }
            self.assertEqual({("settings.py", "l9-neo4j-password-assignment")}, found)


#: The line gitleaks alert 180 of Quantum-L9/l9-graphiti-memory flagged
#: (`.l9/deployment.yaml:493`): the value is another variable, not a literal.
REFERENCE_NAME = "L9_MEMORY_GRAPH_" + "NEO4J_" + "PASSWORD"
REFERENCE_SAMPLE = (
    "NEO4J_" + "PASSWORD=$" + REFERENCE_NAME + "; unset " + REFERENCE_NAME + ";"
)
#: Values that begin like a reference and carry a literal: still findings.
REFERENCE_LOOKALIKES = {
    "concatenated": "NEO4J_" + "PASSWORD=$" + "VARliteral" + "!9",
    "dollar-literal": "NEO4J_" + "PASSWORD='$" + "9Zq8w" + "Px2Lk'",
    "dollar-symbols": "NEO4J_" + "PASSWORD=$" + "$!Zq8w" + "Px2Lk9",
    "two-references": "NEO4J_" + "PASSWORD=$" + "FIRST" + "$" + "SECOND",
}
#: Secrets the allowlist must never match, whatever regex captured them.
NOT_A_PURE_REFERENCE = (
    "${" + "X:-" + "Zq8wPx2Lk9" + "}",
    "${" + "X}" + "Zq8wPx2Lk9",
    "$(" + "cat secret" + ")",
    "$" + "9abcdefgh",
    "$",
    "${}",
    "${" + "X",
    "$" + "X}",
    "Zq8wPx2Lk9$" + "X",
    "$" + "X\n" + "Zq8wPx2Lk9",
)


class VariableReferenceTests(unittest.TestCase):
    """A value that is only ``$NAME`` / ``${NAME}`` is not a literal (2026-12-29)."""

    def rule(self) -> dict[str, Any]:
        return {
            rule["id"]: rule for rule in tomllib.loads(preset_core_rules())["rules"]
        }[NEO4J_RULE]

    def reference_patterns(self) -> list[str]:
        [allow] = [
            allow
            for allow in self.rule()["allowlists"]
            if "variable reference" in allow["description"]
        ]
        self.assertEqual("secret", allow["regexTarget"])
        return allow["regexes"]

    def secret(self, sample: str) -> str:
        rule = self.rule()
        match = go_regex(rule).search(sample)
        self.assertIsNotNone(match, f"the rule's regex matches {sample!r}")
        return match.group(rule["secretGroup"])

    def allowlisted(self, secret: str) -> bool:
        # Go's `$` (no multi-line flag) is the end of the text; Python's also
        # accepts a final newline, so the comparison here is a full match.
        return any(
            re.fullmatch(pattern.removeprefix("^").removesuffix("$"), secret)
            for allow in self.rule()["allowlists"]
            for pattern in allow["regexes"]
        )

    def test_the_pattern_is_anchored_at_both_ends(self) -> None:
        [pattern] = self.reference_patterns()
        self.assertTrue(pattern.startswith("^") and pattern.endswith("$"))

    def test_the_evidence_line_is_allowlisted(self) -> None:
        secret = self.secret(REFERENCE_SAMPLE)
        # The value class has no `;`, so the capture is the reference alone.
        self.assertEqual("$" + REFERENCE_NAME, secret)
        self.assertTrue(self.allowlisted(secret))

    def test_the_braced_form_is_allowlisted(self) -> None:
        self.assertTrue(self.allowlisted("${" + REFERENCE_NAME + "}"))
        self.assertTrue(self.allowlisted("${" + "_x1" + "}"))
        # The rule's value class has no brace, so today a braced value is not
        # captured at all; the allowlist covers it should the class widen.
        braced = "NEO4J_" + "PASSWORD=${" + REFERENCE_NAME + "}"
        self.assertIsNone(go_regex(self.rule()).search(braced))

    def test_a_literal_password_is_still_flagged(self) -> None:
        self.assertFalse(self.allowlisted(self.secret(UNREDACTED_SAMPLE)))

    def test_a_reference_carrying_a_literal_is_still_flagged(self) -> None:
        for name, sample in REFERENCE_LOOKALIKES.items():
            with self.subTest(sample=name):
                self.assertFalse(self.allowlisted(self.secret(sample)))

    def test_nothing_but_a_pure_reference_matches(self) -> None:
        for secret in NOT_A_PURE_REFERENCE:
            with self.subTest(secret=secret):
                self.assertFalse(self.allowlisted(secret))

    def test_every_embedded_copy_carries_the_reference_allowlist(self) -> None:
        [pattern] = self.reference_patterns()
        for workflow in (
            "org-ci.yml",
            "security.yml",
            "nightly-sink.yml",
            "promotion-canary.yml",
        ):
            with self.subTest(workflow=workflow):
                text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
                self.assertIn(f"regexes = ['''{pattern}''']", text)

    def test_gitleaks_skips_a_reference_and_flags_the_rest(self) -> None:
        """Real gitleaks, where installed (same skip condition as above)."""
        executable = shutil.which("gitleaks")
        if executable is None:
            self.skipTest("no gitleaks executable on PATH")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "deployment.yaml").write_text(
                REFERENCE_SAMPLE + "\n", encoding="utf-8"
            )
            (root / "src" / "settings.py").write_text(
                UNREDACTED_SAMPLE + "\n", encoding="utf-8"
            )
            for name, sample in REFERENCE_LOOKALIKES.items():
                (root / "src" / f"{name}.sh").write_text(
                    sample + "\n", encoding="utf-8"
                )
            report = root / "report.json"
            subprocess.run(
                [
                    executable,
                    "dir",
                    "--config",
                    str(PRESET),
                    "--no-banner",
                    "--report-format",
                    "json",
                    "--report-path",
                    str(report),
                    str(root / "src"),
                ],
                capture_output=True,
                check=False,
                env={**os.environ, "HOME": tmp},
            )
            found = {
                Path(f["File"]).name
                for f in json.loads(report.read_text())
                if f["RuleID"] == NEO4J_RULE
            }
            self.assertEqual(
                {"settings.py"} | {f"{name}.sh" for name in REFERENCE_LOOKALIKES},
                found,
            )


# --- gitleaks default rules Core narrows (2026-12-29) ------------------------
#
# Every sample below is built at run time, never written whole: this file is
# scanned by the same rules, and a made-up token in one piece would be a
# finding of its own.

WORKFLOWS_WITH_THE_RULES = (
    "org-ci.yml",
    "security.yml",
    "nightly-sink.yml",
    "promotion-canary.yml",
)
BASE62 = "".join(
    chr(c)
    for a, b in (("a", "z"), ("A", "Z"), ("0", "9"))
    for c in range(ord(a), ord(b) + 1)
)
BASE64URL = BASE62 + "_-"
LOWER, UPPER, DIGITS = BASE62[:26], BASE62[26:52], BASE62[52:]


def made_up(label: str, length: int, alphabet: str = BASE62) -> str:
    """A deterministic value with the look of a random one; never a credential."""
    out: list[str] = []
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(f"{label}:{counter}".encode()).digest()
        out.extend(alphabet[byte % len(alphabet)] for byte in block)
        counter += 1
    return "".join(out[:length])


def narrowing(rule_id: str) -> dict[str, Any]:
    [allow] = core_rules_by_id()[rule_id]["allowlists"]
    return allow


def go_fullmatch(pattern: str, text: str) -> bool:
    """Go's ``^``/``$`` without the multi-line flag are the ends of the text.

    Python's ``$`` also accepts a final newline, so compare as a full match.
    """
    assert pattern.startswith("^") and pattern.endswith("$"), pattern
    return re.fullmatch(pattern[1:-1], text) is not None


def gitleaks_findings(config: str, files: dict[str, str]) -> set[tuple[str, str]]:
    """(file name, rule id) of every finding of a real gitleaks on ``files``."""
    executable = shutil.which("gitleaks")
    assert executable is not None
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        for name, text in files.items():
            (root / "src" / name).write_bytes(text.encode("utf-8"))
        (root / "config.toml").write_text(config, encoding="utf-8")
        report = root / "report.json"
        subprocess.run(
            [
                executable,
                "dir",
                "--config",
                str(root / "config.toml"),
                "--no-banner",
                "--report-format",
                "json",
                "--report-path",
                str(report),
                str(root / "src"),
            ],
            capture_output=True,
            check=False,
            env={**os.environ, "HOME": tmp},
        )
        return {
            (Path(f["File"]).name, f["RuleID"]) for f in json.loads(report.read_text())
        }


DEFAULTS_ONLY = "[extend]\nuseDefault = true\n"
PAT_PREFIX = "gh" + "p_"
#: The eight placeholder bodies: one alphabet and the ten digits, in order.
PLACEHOLDER_BODIES = tuple(
    body
    for letters in (LOWER, UPPER)
    for digits in (DIGITS, DIGITS[1:] + DIGITS[0])
    for body in (letters + digits, digits + letters)
)
#: Bodies of the right length that are not a placeholder: still findings.
PAT_NEAR_MISSES = {
    "random": made_up("pat-random", 36),
    "starts-abc": LOWER[:3] + made_up("pat-abc", 33),
    "starts-with-the-alphabet": LOWER + made_up("pat-tail", 10),
    "two-swapped": LOWER + DIGITS[:8] + DIGITS[9] + DIGITS[8],
    "one-changed": LOWER[:12] + "Q" + LOWER[13:] + DIGITS,
    "reversed": (LOWER + DIGITS)[::-1],
    "mixed-case-alphabet": LOWER[:13] + UPPER[13:] + DIGITS,
    "lower-then-upper": LOWER + UPPER[:10],
}


class PlaceholderTokenTests(unittest.TestCase):
    """`github-pat` skips a token whose body is the alphabet and digits in order."""

    def pattern(self) -> str:
        allow = narrowing("github-pat")
        self.assertEqual("secret", allow["regexTarget"])
        [pattern] = allow["regexes"]
        return pattern

    def test_every_sample_has_the_shape_the_default_rule_matches(self) -> None:
        # gitleaks 8.24.3 `github-pat`: the prefix and exactly 36 of [0-9a-zA-Z].
        shape = re.compile(re.escape(PAT_PREFIX) + r"[0-9a-zA-Z]{36}")
        for body in (*PLACEHOLDER_BODIES, *PAT_NEAR_MISSES.values()):
            with self.subTest(body=body):
                self.assertIsNotNone(shape.fullmatch(PAT_PREFIX + body))

    def test_the_placeholders_are_allowlisted(self) -> None:
        self.assertEqual(8, len(set(PLACEHOLDER_BODIES)))
        for body in PLACEHOLDER_BODIES:
            with self.subTest(body=body):
                self.assertTrue(go_fullmatch(self.pattern(), PAT_PREFIX + body))

    def test_a_token_that_is_not_a_placeholder_is_still_flagged(self) -> None:
        for name, body in PAT_NEAR_MISSES.items():
            with self.subTest(sample=name):
                self.assertFalse(go_fullmatch(self.pattern(), PAT_PREFIX + body))

    def test_a_placeholder_with_anything_around_it_is_still_flagged(self) -> None:
        placeholder = PAT_PREFIX + PLACEHOLDER_BODIES[0]
        for secret in (placeholder + "x", "x" + placeholder, placeholder + "\n"):
            with self.subTest(secret=secret):
                self.assertFalse(go_fullmatch(self.pattern(), secret))

    def test_the_pattern_lists_literals_only(self) -> None:
        """No character class or repetition: it can match only the eight bodies."""
        body = self.pattern().removeprefix("^" + PAT_PREFIX).removesuffix("$")
        self.assertRegex(body, r"^[A-Za-z0-9(?:|)]+$")

    def test_every_embedded_copy_carries_the_allowlist(self) -> None:
        for workflow in WORKFLOWS_WITH_THE_RULES:
            with self.subTest(workflow=workflow):
                text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
                self.assertIn(f"regexes = ['''{self.pattern()}''']", text)

    def test_gitleaks_skips_the_placeholders_and_flags_the_rest(self) -> None:
        """Real gitleaks, where installed (same skip condition as above)."""
        if shutil.which("gitleaks") is None:
            self.skipTest("no gitleaks executable on PATH")
        placeholders = {
            f"placeholder-{index}.md": f"Authorization: token {PAT_PREFIX}{body}\n"
            for index, body in enumerate(PLACEHOLDER_BODIES)
        }
        near = {
            f"{name}.md": f"Authorization: token {PAT_PREFIX}{body}\n"
            for name, body in PAT_NEAR_MISSES.items()
        }
        files = {**placeholders, **near}

        def pats(config: str) -> set[str]:
            return {
                name
                for name, rule in gitleaks_findings(config, files)
                if rule == "github-pat"
            }

        # The defaults alone flag every file; the preset drops the placeholders
        # and nothing else.
        self.assertEqual(set(files), pats(DEFAULTS_ONLY))
        self.assertEqual(set(near), pats(PRESET.read_text(encoding="utf-8")))


#: A value of the SonarCloud issue-key shape: 20 base64url characters (15
#: bytes, the first 6 a millisecond timestamp), `AZ` for 2024-06 to 2026-08.
def issue_key(label: str) -> str:
    return "AZ" + made_up(label, 18, BASE64URL)


#: Lines of an issue register: the value is an issue key, not a credential.
#: Labels are chosen so that gitleaks' defaults flag every sample: a value that
#: happens to hold one of that rule's stop words is not a finding to begin with.
ISSUE_KEY_LINES = {
    "list-item": "  - issue_key: " + issue_key("a"),
    "plain": "issue_key: " + issue_key("b2"),
    "snake": "    issue_key: " + issue_key("c"),
    "camel": '    issueKey: "' + issue_key("d") + '"',
    "dash": "issue-key: '" + issue_key("e2") + "'",
    "json": '    "issueKey": "' + issue_key("f") + '",',
    "json-snake": '    "issue_key": "' + issue_key("f2") + '"',
}
#: The same shape where it may be a credential, and other values: findings.
ISSUE_KEY_NEAR_MISSES = {
    # A bare `key` field is deliberately not covered: it is where a real
    # 20-character credential could sit (docs/gitleaks-core-rules.md).
    "bare-key": "key: " + issue_key("s2"),
    "bare-key-list-item": "  - key: " + issue_key("t"),
    "bare-key-json": '    "key": "' + issue_key("u") + '",',
    "token-name": "token: " + issue_key("g"),
    "secret-name": "secret: " + issue_key("h"),
    "api-key-name": "api_" + "key: " + issue_key("i"),
    "client-key-name": "client_" + "key: " + issue_key("j2"),
    "two-words": "private " + "key: " + issue_key("k"),
    "upper-case-name": "KEY: " + issue_key("l"),
    "assignment": "key = " + issue_key("m"),
    "assignment-issue-key": "issue_key = " + issue_key("m2"),
    "longer-value": "issue_key: " + issue_key("n") + made_up("n-tail", 3),
    "other-prefix": "issue_key: " + "Bq" + made_up("o", 18, BASE64URL),
    "random-api-key": "api_" + "key: " + made_up("p", 40),
    "random-under-key": "key: " + made_up("q", 40),
    "random-under-issue-key": "issue_key: " + made_up("q2", 40),
    "something-after": "issue_key: " + issue_key("r") + " " + made_up("r-tail", 12),
}


class SonarIssueKeyTests(unittest.TestCase):
    """`generic-api-key` skips a SonarCloud issue key alone under an issue-key field."""

    def pattern(self) -> str:
        allow = narrowing("generic-api-key")
        self.assertEqual("line", allow["regexTarget"])
        [pattern] = allow["regexes"]
        return pattern

    def allowlisted(self, line: str) -> bool:
        # gitleaks' "line" target starts at the newline that ends the line
        # before it, except on the first line of the text it scanned.
        return all(
            go_fullmatch(self.pattern(), prefix + line + ending)
            for prefix in ("", "\n")
            for ending in ("", "\r")
        )

    def not_allowlisted(self, line: str) -> bool:
        return not any(
            go_fullmatch(self.pattern(), prefix + line + ending)
            for prefix in ("", "\n")
            for ending in ("", "\r")
        )

    def test_the_pattern_has_no_multi_line_flag(self) -> None:
        """With one, a key line anywhere in the target would excuse another line."""
        self.assertNotIn("(?", self.pattern().replace("(?:", ""))

    def test_an_issue_key_under_its_field_is_allowlisted(self) -> None:
        for name, line in ISSUE_KEY_LINES.items():
            with self.subTest(sample=name):
                self.assertTrue(self.allowlisted(line))

    def test_the_shape_elsewhere_and_other_values_are_still_flagged(self) -> None:
        for name, line in ISSUE_KEY_NEAR_MISSES.items():
            with self.subTest(sample=name):
                self.assertTrue(self.not_allowlisted(line))

    def test_a_key_line_does_not_excuse_the_line_after_it(self) -> None:
        two_lines = (
            ISSUE_KEY_LINES["plain"] + "\n" + ISSUE_KEY_NEAR_MISSES["random-under-key"]
        )
        self.assertFalse(go_fullmatch(self.pattern(), two_lines))
        self.assertFalse(go_fullmatch(self.pattern(), "\n" + two_lines))

    def test_every_embedded_copy_carries_the_allowlist(self) -> None:
        for workflow in WORKFLOWS_WITH_THE_RULES:
            with self.subTest(workflow=workflow):
                text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
                self.assertIn(f"regexes = ['''{self.pattern()}''']", text)

    def test_gitleaks_skips_the_issue_keys_and_flags_the_rest(self) -> None:
        """Real gitleaks, where installed (same skip condition as above)."""
        if shutil.which("gitleaks") is None:
            self.skipTest("no gitleaks executable on PATH")
        register = {
            f"register-{name}.yaml": "issues:\n" + line + "\n    rule: x\n"
            for name, line in ISSUE_KEY_LINES.items()
        }
        register["register-crlf.yaml"] = (
            "issues:\r\n" + ISSUE_KEY_LINES["list-item"] + "\r\n    rule: x\r\n"
        )
        near = {
            f"{name}.yaml": "settings:\n" + line + "\n    rule: x\n"
            for name, line in ISSUE_KEY_NEAR_MISSES.items()
        }
        # No final newline: gitleaks then takes the whole text as the "line".
        near["last-line.yaml"] = (
            ISSUE_KEY_LINES["plain"] + "\n" + ISSUE_KEY_NEAR_MISSES["random-under-key"]
        )
        files = {**register, **near}

        def generic(config: str) -> set[str]:
            return {
                name
                for name, rule in gitleaks_findings(config, files)
                if rule == "generic-api-key"
            }

        self.assertEqual(set(files), generic(DEFAULTS_ONLY))
        self.assertEqual(set(near), generic(PRESET.read_text(encoding="utf-8")))

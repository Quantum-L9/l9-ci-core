"""The binding census: every Quantum-L9 reference found and classified (AGENTS.md section 86).

The organization is a stand-in reader serving workflow files; Core's history
is a stand-in that answers which surface exists at which ref. Nothing reaches
GitHub.
"""

from __future__ import annotations

import base64
import pathlib
import shutil
import sys
import tempfile
import unittest
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import census, defaults  # noqa: E402

CORE = "Quantum-L9/l9-ci-core"
Q = "a" * 40
OLD = "b" * 40
ACTION = ".github/actions/provision-sdk"
WORKFLOW = ".github/workflows/publish-analysis.yml"


class History(census.CoreHistory):
    """Surfaces present per ref; anything unlisted is absent."""

    def __init__(self, present: dict[str, set[str]]) -> None:
        super().__init__(ROOT, Q)
        self.present = present

    def has(self, surface: str, ref: str) -> bool | None:
        if ref not in self.present:
            return None
        return surface in self.present[ref]


def admissions(**changes: object) -> census.Admissions:
    base = {
        "core_ref": {
            ("quantum-l9/consumer", ".github/workflows/l9-analysis.yml"): frozenset(
                {ACTION, WORKFLOW}
            )
        },
        "workflow_refs": frozenset(
            {
                (
                    "quantum-l9/consumer",
                    ".github/workflows/release.yml",
                    "quantum-l9/producer",
                    ".github/workflows/accept.yml",
                )
            }
        ),
        "exceptions": (
            defaults.Exception_(
                repository="Quantum-L9/declined",
                kind="unadmitted",
                reason="founder decision",
                decided="2026-12-21",
            ),
        ),
    }
    base.update(changes)
    return census.Admissions(**base)  # type: ignore[arg-type]


def ref(repository: str, file: str, line: str) -> census.Reference:
    (found,) = census.references(repository, file, line)
    return found


def every_surface() -> History:
    surfaces = {ACTION, WORKFLOW, ".github/actions/install-consumer-ci"}
    return History({Q: surfaces, OLD: surfaces, "v2": surfaces})


class ParseTests(unittest.TestCase):
    def test_every_uses_form_is_seen(self) -> None:
        text = "\n".join(
            [
                f"      - uses: {CORE}/{ACTION}@{OLD} # pinned",
                f"    uses: '{CORE}/{WORKFLOW}@{OLD}'",
                "      - uses: quantum-l9/producer/.github/workflows/accept.yml@main",
                f"      # uses: {CORE}/{ACTION}@{OLD}",
                "      - uses: actions/checkout@v4",
                "      - uses: ./.github/actions/local",
            ]
        )
        found = census.references("Quantum-L9/consumer", "f.yml", text)
        self.assertEqual([1, 2, 3], [r.line for r in found])
        self.assertEqual("Quantum-L9/producer", found[2].producer)
        self.assertEqual(WORKFLOW, found[1].surface)

    def test_a_placeholder_is_seen_and_obsolete(self) -> None:
        reference = ref("Quantum-L9/tmpl", "f.yml", f"      - uses: {CORE}/...@...")
        result = census.classify(reference, admissions(), every_surface(), False)
        self.assertEqual(census.OBSOLETE, result.klass)


class ClassifyTests(unittest.TestCase):
    def classify(
        self,
        line: str,
        repository: str = "Quantum-L9/consumer",
        file: str = ".github/workflows/l9-analysis.yml",
        history: census.CoreHistory | None = None,
        archived: bool = False,
    ) -> census.Reference:
        return census.classify(
            ref(repository, file, line),
            admissions(),
            history or every_surface(),
            archived,
        )

    def test_an_admitted_surface_is_managed(self) -> None:
        self.assertEqual(
            census.MANAGED, self.classify(f"uses: {CORE}/{ACTION}@{OLD}").klass
        )

    def test_an_unpermitted_surface_of_an_admitted_file_is_unexplained(self) -> None:
        result = self.classify(
            f"uses: {CORE}/.github/actions/install-consumer-ci@{OLD}"
        )
        self.assertEqual(census.UNEXPLAINED, result.klass)
        self.assertIn("not this surface", result.reason)

    def test_an_unadmitted_core_reference_is_unexplained(self) -> None:
        result = self.classify(
            f"uses: {CORE}/{ACTION}@{OLD}", file=".github/workflows/x.yml"
        )
        self.assertEqual(census.UNEXPLAINED, result.klass)

    def test_cores_own_pins_are_core_self(self) -> None:
        result = self.classify(
            f"uses: {CORE}/{ACTION}@{OLD}",
            repository=CORE,
            file=".github/workflows/org-ci.yml",
        )
        self.assertEqual(census.MANAGED, result.klass)
        self.assertIn("core-self", result.reason)

    def test_v2_follows_the_tag(self) -> None:
        result = self.classify(
            f"uses: {CORE}/.github/actions/install-consumer-ci@v2",
            file=".github/workflows/ci.yml",
        )
        self.assertEqual(census.MANAGED, result.klass)

    def test_an_exception_is_excepted_with_its_reason(self) -> None:
        result = self.classify(
            f"uses: {CORE}/{ACTION}@{OLD}", repository="Quantum-L9/declined"
        )
        self.assertEqual(census.EXCEPTED, result.klass)
        self.assertIn("2026-12-21", result.reason)

    def test_an_archived_repository_is_obsolete(self) -> None:
        result = self.classify(
            f"uses: {CORE}/{ACTION}@{OLD}", file="x.yml", archived=True
        )
        self.assertEqual(census.OBSOLETE, result.klass)

    def test_a_surface_the_qualified_revision_lacks_is_broken(self) -> None:
        history = History({Q: set(), OLD: {ACTION}})
        result = self.classify(f"uses: {CORE}/{ACTION}@{OLD}", history=history)
        self.assertEqual(census.BROKEN, result.klass)
        self.assertIn("resolves only at", result.reason)

    def test_a_surface_absent_everywhere_is_broken(self) -> None:
        history = History({Q: set(), OLD: set()})
        result = self.classify(f"uses: {CORE}/{ACTION}@{OLD}", history=history)
        self.assertEqual(census.BROKEN, result.klass)

    def test_an_admitted_non_core_edge_is_managed(self) -> None:
        result = self.classify(
            "uses: Quantum-L9/producer/.github/workflows/accept.yml@" + OLD,
            file=".github/workflows/release.yml",
        )
        self.assertEqual(census.MANAGED, result.klass)

    def test_an_unadmitted_non_core_edge_is_untracked_not_unexplained(self) -> None:
        result = self.classify("uses: Quantum-L9/.github/.github/workflows/gov.yml@v1")
        self.assertEqual(census.UNTRACKED, result.klass)


class RunTests(unittest.TestCase):
    def reader(self, repos: dict[str, dict[str, str] | None]):
        def read(url: str, token: str):
            parsed = urllib.parse.urlparse(url)
            if parsed.path.startswith("/orgs/"):
                page = int(urllib.parse.parse_qs(parsed.query)["page"][0])
                listing = [
                    {"full_name": name, "archived": name.endswith("-old")}
                    for name in repos
                ]
                return 200, listing if page == 1 else []
            parts = parsed.path.split("/")
            name, path = "/".join(parts[2:4]), "/".join(parts[5:])
            files = repos[name]
            if files is None:
                return 500, {}
            if path == ".github/workflows":
                return 200, [{"name": n, "type": "file"} for n in files]
            text = files[path.rsplit("/", 1)[1]]
            return 200, {"content": base64.b64encode(text.encode()).decode()}

        return read

    def test_a_census_counts_and_reports_unreadable_repositories(self) -> None:
        repos: dict[str, dict[str, str] | None] = {
            "Quantum-L9/consumer": {
                "l9-analysis.yml": f"uses: {CORE}/{ACTION}@{OLD}\nuses: {CORE}/{WORKFLOW}@{OLD}\n",
                "other.yml": f"uses: {CORE}/{ACTION}@{OLD}\n",
                "README.md": f"uses: {CORE}/{ACTION}@{OLD}\n",
            },
            "Quantum-L9/thing-old": {"x.yml": f"uses: {CORE}/{ACTION}@{OLD}\n"},
            "Quantum-L9/locked": None,
        }
        document = census.run(
            "Quantum-L9", "t", self.reader(repos), admissions(), every_surface()
        )
        summary = document["summary"]
        self.assertEqual(census.SCHEMA, document["schema"])
        self.assertEqual(2, summary["managed"])
        self.assertEqual(1, summary["unexplained"])
        self.assertEqual(1, summary["obsolete"])
        self.assertEqual(1, summary["unreadable"])
        self.assertEqual(1, summary["core_unexplained"])
        self.assertAlmostEqual(2 / 3, summary["core_coverage"])
        self.assertTrue(any("unexplained" in line for line in census.table(document)))


class TagGuardTests(unittest.TestCase):
    def census_of(self, surface: str) -> dict:
        return {
            "references": [
                {
                    "repository": "Quantum-L9/consumer",
                    "file": ".github/workflows/ci.yml",
                    "line": 3,
                    "producer": CORE,
                    "surface": surface,
                    "ref": "v2",
                }
            ]
        }

    def blocked(self, present: dict[str, set[str]]) -> int:
        history = History(present)
        return len(census.v2_blockers(self.census_of(ACTION), history, OLD, Q))

    def test_a_move_that_would_break_a_v2_user_is_blocked(self) -> None:
        self.assertEqual(1, self.blocked({OLD: {ACTION}, Q: set()}))

    def test_an_already_broken_v2_user_does_not_block(self) -> None:
        self.assertEqual(0, self.blocked({OLD: set(), Q: set()}))

    def test_a_surface_kept_at_the_target_does_not_block(self) -> None:
        self.assertEqual(0, self.blocked({OLD: {ACTION}, Q: {ACTION}}))

    def test_an_archived_v2_user_does_not_block(self) -> None:
        archived = self.census_of(ACTION)
        archived["references"][0]["class"] = census.OBSOLETE
        history = History({OLD: {ACTION}, Q: set()})
        self.assertEqual([], census.v2_blockers(archived, history, OLD, Q))

    def test_a_user_whose_current_commit_cannot_be_read_blocks(self) -> None:
        self.assertEqual(1, self.blocked({Q: set()}))


class ExceptionPolicyTests(unittest.TestCase):
    def policy(self, body: str) -> pathlib.Path:
        folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        path = folder / "binding-defaults.yaml"
        path.write_text(body, encoding="utf-8")
        return path

    def test_the_organization_policy_parses_and_admits_the_decided_consumers(
        self,
    ) -> None:
        names = {e.repository for e in defaults.exceptions()}
        self.assertEqual(
            {
                "Quantum-L9/DeckhouseOdoo",
                "Quantum-L9/igorbot",
                "Quantum-L9/infisical-config",
            },
            names,
        )
        admitted = census.Admissions.load()
        for repository in ("llm-router", "l9-pr-repair", "l9-dependency-template"):
            self.assertIn(
                (f"quantum-l9/{repository}", ".github/workflows/l9-analysis.yml"),
                admitted.core_ref,
            )

    def test_an_entry_without_a_reason_or_date_is_refused(self) -> None:
        for entry in (
            "  - {repository: a/b, kind: unadmitted, decided: '2026-12-21'}",
            "  - {repository: a/b, kind: maybe, reason: r, decided: '2026-12-21'}",
            "  - {repository: a/b, kind: frozen, reason: r, decided: soon}",
        ):
            with self.subTest(entry=entry):
                with self.assertRaises(defaults.DefaultsInvalid):
                    defaults.exceptions(self.policy(f"exceptions:\n{entry}\n"))


if __name__ == "__main__":
    unittest.main()

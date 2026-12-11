"""Release runner: registry candidates, dispatch path, schedule enumeration.

The GitHub REST API is stubbed at the engine's transport boundary; the
registry text is a fixture parsed by Core's real registry reader.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
import urllib.parse
import unittest.mock as mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from support import API  # noqa: E402

from l9_release.errors import ReleaseInfrastructureError, ReleaseRefused  # noqa: E402
from l9_release.github import Response  # noqa: E402
from l9_release.runner import (  # noqa: E402
    OrgClient,
    candidates,
    current_members,
    discover,
    lifecycle_exclusions,
    organization_candidates,
    registry_module,
    run,
)

OWNER = "Quantum-L9"


def entry(name: str, lifecycle: str = "current", owner: str = OWNER) -> str:
    return (
        f"  - id: {name.lower()}\n"
        "    coordinate:\n"
        "      provider: github\n"
        f"      organization: {owner}\n"
        f"      repository: {name}\n"
        f"    lifecycle: {lifecycle}\n"
        "    class_ref: l9.repository-class/l9@1\n"
    )


REGISTRY = (
    "schema: l9.repository-registry/v1\n"
    "artifact_id: l9.repository-registry/global@1\n"
    "canonical: true\n"
    "repositories:\n"
    + entry("l9-meta-injector")
    + entry("l9-ci-core")
    + entry("l9-constellation-topology")
    + entry("l9-old-thing", lifecycle="retired")
    + entry("archived-one")
    + entry("undeclared")
    + entry("flaky")
    + entry("elsewhere", owner="Other-Org")
)


DECLARATION = {
    "schema": "l9.release/v1",
    "adapter": "python-uv",
    "version_authority": "pyproject.toml",
    "changelog": "CHANGELOG.md",
    "major_tag": False,
}


def contents(document: object, raw: bytes | None = None) -> bytes:
    """A ``GET /repos/{r}/contents/{path}`` file response carrying ``document``.

    GitHub wraps the base64 at 60 columns with newlines (observed live), so the
    fixture does too.
    """

    payload = raw if raw is not None else json.dumps(document).encode()
    encoded = base64.b64encode(payload).decode()
    wrapped = "\n".join(encoded[i : i + 60] for i in range(0, len(encoded), 60))
    return json.dumps(
        {"type": "file", "encoding": "base64", "content": wrapped + "\n"}
    ).encode()


class FakeOrgApi:
    """``GET /repos/{r}`` and ``GET /repos/{r}/contents/.l9/release.json``."""

    def __init__(self) -> None:
        self.repos = {
            "l9-meta-injector": {"default_branch": "main"},
            "l9-constellation-topology": {"default_branch": "main"},
            "archived-one": {"default_branch": "main", "archived": True},
            "undeclared": {"default_branch": "trunk"},
            "flaky": {"default_branch": "main"},
        }
        self.declared = {
            "l9-meta-injector",
            "l9-constellation-topology",
            "archived-one",
        }
        self.declared_as: dict[str, object] = {}
        self.foreign: list[str] = []
        self.listing_status = 200
        self.total_skew = 0
        self.calls: list[str] = []

    def request(
        self,
        method: str,
        url: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Response:
        parts = urllib.parse.urlsplit(url)
        self.calls.append(f"{method} {parts.path}?{parts.query}")
        assert method == "GET", method
        if parts.path == "/installation/repositories":
            return self.installation(parts.query)
        segments = parts.path.split("/")
        name = segments[3]
        if name == "flaky":
            return Response(500, b"{}")
        if name not in self.repos:
            return Response(404, b"{}")
        if len(segments) == 4:
            return Response(
                200,
                json.dumps(
                    {"full_name": f"{OWNER}/{name}", **self.repos[name]}
                ).encode(),
            )
        ref = urllib.parse.parse_qs(parts.query)["ref"][0]
        assert ref == self.repos[name]["default_branch"], (name, ref)
        assert parts.path.endswith("/contents/.l9/release.json"), parts.path
        if name in self.declared:
            declared = self.declared_as.get(name, DECLARATION)
            if isinstance(declared, bytes):
                return Response(200, declared)
            return Response(200, contents(declared))
        return Response(404, b"{}")

    def installation(self, query: str) -> Response:
        """``GET /installation/repositories``: every repository in ``self.repos``
        plus ``self.foreign``, paged by ``per_page``."""

        params = urllib.parse.parse_qs(query)
        per_page = int(params["per_page"][0])
        page = int(params["page"][0])
        if self.listing_status != 200:
            return Response(self.listing_status, b"{}")
        items = [
            {"full_name": f"{OWNER}/{name}", **data}
            for name, data in sorted(self.repos.items())
        ] + [{"full_name": full, "default_branch": "main"} for full in self.foreign]
        chunk = items[(page - 1) * per_page : page * per_page]
        total = len(items) + self.total_skew
        return Response(
            200, json.dumps({"total_count": total, "repositories": chunk}).encode()
        )


class CandidateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.reader = registry_module()
        self.members = current_members(REGISTRY, OWNER, self.reader)

    def test_current_members_of_the_owner_without_core(self) -> None:
        self.assertEqual(
            [
                "archived-one",
                "flaky",
                "l9-constellation-topology",
                "l9-meta-injector",
                "undeclared",
            ],
            self.members,
        )

    def test_schedule_takes_every_member(self) -> None:
        self.assertEqual(self.members, candidates(self.members, OWNER, None))

    def test_dispatch_narrows_to_one_member(self) -> None:
        for given in (
            "l9-meta-injector",
            "Quantum-L9/l9-meta-injector",
            "quantum-l9/L9-META-INJECTOR",
        ):
            with self.subTest(given=given):
                self.assertEqual(
                    ["l9-meta-injector"], candidates(self.members, OWNER, given)
                )

    def test_dispatch_refusals(self) -> None:
        for given, reason in (
            ("Other-Org/l9-meta-injector", "not a repository of"),
            ("l9-ci-core", "tag-and-release.sh"),
            ("l9-old-thing", "not a current member"),
            ("not-registered", "not a current member"),
            ("bad name", "invalid repository name"),
        ):
            with (
                self.subTest(given=given),
                self.assertRaisesRegex(ReleaseRefused, reason),
            ):
                candidates(self.members, OWNER, given)

    def test_unreadable_registry_fails_closed(self) -> None:
        with self.assertRaises(ReleaseInfrastructureError):
            current_members("schema: something-else\n", OWNER, self.reader)


class ScheduleEnumerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.api = FakeOrgApi()
        self.client = OrgClient(self.api, API)
        self.members = current_members(REGISTRY, OWNER, registry_module())

    def test_enumerates_declared_active_repositories_and_isolates_errors(self) -> None:
        found = discover(self.client, OWNER, self.members, strict=False)
        self.assertEqual(
            [f"{OWNER}/l9-constellation-topology", f"{OWNER}/l9-meta-injector"],
            [target.repository for target in found.targets],
        )
        self.assertEqual(1, len(found.errors))
        self.assertIn("flaky", found.errors[0])
        matrix = json.loads(found.outputs()["matrix"])["include"]
        self.assertEqual(
            {
                "repository": f"{OWNER}/l9-meta-injector",
                "name": "l9-meta-injector",
                "default_branch": "main",
            },
            matrix[1],
        )
        self.assertEqual("2", found.outputs()["count"])
        # The declaration is probed on each repository's own default branch.
        self.assertTrue(
            any(
                "undeclared/contents" in call and "ref=trunk" in call
                for call in self.api.calls
            )
        )


class DispatchPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.api = FakeOrgApi()
        self.client = OrgClient(self.api, API)

    def test_dispatched_declared_repository(self) -> None:
        found = discover(self.client, OWNER, ["l9-meta-injector"], strict=True)
        self.assertEqual(
            [f"{OWNER}/l9-meta-injector"],
            [target.repository for target in found.targets],
        )
        self.assertEqual([], found.errors)

    def test_dispatch_is_strict(self) -> None:
        for name, error in (
            ("undeclared", ReleaseRefused),
            ("archived-one", ReleaseRefused),
            ("not-visible", ReleaseRefused),
            ("flaky", ReleaseInfrastructureError),
        ):
            with self.subTest(name=name), self.assertRaises(error):
                discover(self.client, OWNER, [name], strict=True)


ORG_REGISTRY = REGISTRY + entry("superseded-one", lifecycle="superseded")


def org_api() -> FakeOrgApi:
    """The installation as organization discovery sees it: the registry
    fixture's repositories plus one of every exclusion case."""

    api = FakeOrgApi()
    api.repos.update(
        {
            "l9-ci-core": {"default_branch": "main"},
            "l9-old-thing": {"default_branch": "main"},
            "superseded-one": {"default_branch": "main"},
            "disabled-one": {"default_branch": "main", "disabled": True},
            "invalid-decl": {"default_branch": "main"},
            "garbled": {"default_branch": "main"},
            "unlisted-new": {"default_branch": "main"},
        }
    )
    api.declared |= {
        "l9-ci-core",
        "l9-old-thing",
        "superseded-one",
        "disabled-one",
        "invalid-decl",
        "garbled",
        "unlisted-new",
    }
    api.declared_as["invalid-decl"] = {**DECLARATION, "adapter": "cargo"}
    api.declared_as["garbled"] = contents(None, raw=b"{not json")
    api.foreign = ["Other-Org/l9-meta-injector"]
    return api


class OrganizationCandidateTests(unittest.TestCase):
    """Registry-free enrolment: the installation lists, the registry only excludes."""

    def setUp(self) -> None:
        self.api = org_api()
        self.client = OrgClient(self.api, API)
        self.items = self.client.installation_repositories()
        self.excluded = lifecycle_exclusions(ORG_REGISTRY, registry_module())

    def test_registry_only_excludes_superseded_and_retired(self) -> None:
        self.assertEqual(
            {
                "quantum-l9/l9-old-thing": "retired",
                "quantum-l9/superseded-one": "superseded",
            },
            self.excluded,
        )

    def test_schedule_candidates_exclude_every_ineligible_repository(self) -> None:
        self.assertEqual(
            [
                "flaky",
                "garbled",
                "invalid-decl",
                "l9-constellation-topology",
                "l9-meta-injector",
                "undeclared",
                "unlisted-new",
            ],
            organization_candidates(self.items, OWNER, self.excluded, None),
        )

    def test_an_unlisted_repository_enrols_without_any_registry_change(self) -> None:
        self.assertNotIn("quantum-l9/unlisted-new", self.excluded)
        self.assertEqual(
            ["unlisted-new"],
            organization_candidates(self.items, OWNER, self.excluded, "unlisted-new"),
        )

    def test_dispatch_refusals(self) -> None:
        for given, reason in (
            ("l9-old-thing", "is retired in the L9 repository registry"),
            ("superseded-one", "is superseded in the L9 repository registry"),
            ("archived-one", "is archived"),
            ("disabled-one", "is disabled"),
            ("l9-ci-core", "tag-and-release.sh"),
            ("Quantum-L9/l9-ci-core", "tag-and-release.sh"),
            ("not-installed", "not readable by the release App installation"),
            ("Other-Org/l9-meta-injector", "not a repository of"),
            ("bad name", "invalid repository name"),
        ):
            with (
                self.subTest(given=given),
                self.assertRaisesRegex(ReleaseRefused, reason),
            ):
                organization_candidates(self.items, OWNER, self.excluded, given)

    def test_other_owners_in_the_listing_never_enrol(self) -> None:
        chosen = organization_candidates(self.items, OWNER, self.excluded, None)
        self.assertTrue(all("/" not in name for name in chosen))
        self.assertIn(
            "Other-Org/l9-meta-injector", [item["full_name"] for item in self.items]
        )

    def test_owner_is_constrained_to_quantum_l9(self) -> None:
        with self.assertRaisesRegex(ReleaseRefused, "constrained to Quantum-L9"):
            organization_candidates(self.items, "Other-Org", self.excluded, None)

    def test_unreadable_registry_fails_closed(self) -> None:
        with self.assertRaises(ReleaseInfrastructureError):
            lifecycle_exclusions("schema: something-else\n", registry_module())


class InstallationListingTests(unittest.TestCase):
    def test_pages_until_total(self) -> None:
        api = org_api()
        with mock.patch("l9_release.runner.PAGE_SIZE", 3):
            items = OrgClient(api, API).installation_repositories()
        self.assertEqual(len(api.repos) + len(api.foreign), len(items))
        self.assertGreater(
            sum("/installation/repositories" in call for call in api.calls), 1
        )

    def test_listing_failure_is_infrastructure(self) -> None:
        api = org_api()
        api.listing_status = 403
        client = OrgClient(api, API)
        with self.assertRaisesRegex(ReleaseInfrastructureError, "HTTP 403"):
            client.installation_repositories()

    def test_short_listing_is_refused(self) -> None:
        api = org_api()
        api.total_skew = 5
        client = OrgClient(api, API)
        with self.assertRaisesRegex(ReleaseInfrastructureError, "returned"):
            client.installation_repositories()


class DeclarationValidationTests(unittest.TestCase):
    """The declaration is validated against ``l9.release/v1`` at discovery."""

    def setUp(self) -> None:
        self.client = OrgClient(org_api(), API)
        self.names = organization_candidates(
            self.client.installation_repositories(),
            OWNER,
            lifecycle_exclusions(ORG_REGISTRY, registry_module()),
            None,
        )

    def test_schedule_reports_invalid_and_skips_undeclared(self) -> None:
        found = discover(self.client, OWNER, self.names, strict=False)
        self.assertEqual(
            [
                f"{OWNER}/l9-constellation-topology",
                f"{OWNER}/l9-meta-injector",
                f"{OWNER}/unlisted-new",
            ],
            [target.repository for target in found.targets],
        )
        problems = "\n".join(found.errors)
        self.assertEqual(3, len(found.errors), problems)
        self.assertIn("flaky", problems)
        self.assertIn("invalid-decl", problems)
        self.assertIn("adapter must be one of", problems)
        self.assertIn("garbled", problems)
        self.assertIn("not readable JSON", problems)
        self.assertNotIn("undeclared", problems)

    def test_unhashable_field_values_are_isolated_not_fatal(self) -> None:
        # Codex review on #544: `"adapter": []` once raised TypeError, which
        # escaped discover() and aborted discovery for every repository.
        for value in ([], {}, ["python-uv"]):
            with self.subTest(adapter=value):
                api = org_api()
                api.declared_as["invalid-decl"] = {**DECLARATION, "adapter": value}
                client = OrgClient(api, API)
                found = discover(
                    client, OWNER, ["invalid-decl", "l9-meta-injector"], strict=False
                )
                self.assertEqual(
                    [f"{OWNER}/l9-meta-injector"],
                    [target.repository for target in found.targets],
                )
                (problem,) = found.errors
                self.assertIn("invalid-decl", problem)
                self.assertIn("adapter must be one of", problem)
                with self.assertRaisesRegex(ReleaseRefused, "adapter must be one of"):
                    discover(client, OWNER, ["invalid-decl"], strict=True)

    def test_dispatch_is_strict_on_every_declaration_failure(self) -> None:
        for name, error in (
            ("invalid-decl", ReleaseRefused),
            ("garbled", ReleaseRefused),
            ("undeclared", ReleaseRefused),
            ("flaky", ReleaseInfrastructureError),
        ):
            with self.subTest(name=name), self.assertRaises(error):
                discover(self.client, OWNER, [name], strict=True)

    def test_a_directory_at_the_declaration_path_is_refused(self) -> None:
        api = org_api()
        api.declared_as["unlisted-new"] = json.dumps(
            [{"type": "file", "name": "x"}]
        ).encode()
        client = OrgClient(api, API)
        with self.assertRaisesRegex(ReleaseRefused, "not a regular file"):
            discover(client, OWNER, ["unlisted-new"], strict=True)


class CommandLineTests(unittest.TestCase):
    def test_members_then_discover_write_workflow_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = pathlib.Path(tmp) / "registry.yaml"
            registry.write_text(REGISTRY, encoding="utf-8")
            outputs = pathlib.Path(tmp) / "out"
            with (
                mock.patch.dict(
                    os.environ, {"GITHUB_OUTPUT": str(outputs), "GITHUB_API_URL": API}
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    0,
                    run(
                        [
                            "members",
                            "--owner",
                            OWNER,
                            "--repository",
                            "l9-meta-injector",
                            "--registry-file",
                            str(registry),
                        ]
                    ),
                )
                self.assertEqual(
                    0,
                    run(
                        [
                            "discover",
                            "--owner",
                            OWNER,
                            "--members",
                            "l9-meta-injector",
                            "--strict",
                        ],
                        transport=FakeOrgApi(),
                    ),
                )
            lines = dict(
                line.split("=", 1)
                for line in outputs.read_text(encoding="utf-8").splitlines()
            )
        self.assertEqual("l9-meta-injector", lines["repositories"])
        self.assertEqual("1", lines["count"])
        self.assertEqual("[]", lines["errors"])
        self.assertEqual(
            f"{OWNER}/l9-meta-injector",
            json.loads(lines["matrix"])["include"][0]["repository"],
        )

    def test_organization_command_writes_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = pathlib.Path(tmp) / "registry.yaml"
            registry.write_text(ORG_REGISTRY, encoding="utf-8")
            outputs = pathlib.Path(tmp) / "out"
            with (
                mock.patch.dict(
                    os.environ, {"GITHUB_OUTPUT": str(outputs), "GITHUB_API_URL": API}
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    0,
                    run(
                        [
                            "organization",
                            "--owner",
                            OWNER,
                            "--repository",
                            "unlisted-new",
                            "--registry-file",
                            str(registry),
                        ],
                        transport=org_api(),
                    ),
                )
            lines = dict(
                line.split("=", 1)
                for line in outputs.read_text(encoding="utf-8").splitlines()
            )
        self.assertEqual("unlisted-new", lines["repositories"])
        self.assertEqual("1", lines["count"])

    def test_registry_file_outside_working_and_temp_dirs_is_refused(self) -> None:
        # Sonar pythonsecurity:S8707 on #544: the CLI-named registry file is
        # confined, never followed outside the working and temp directories.
        outside = pathlib.Path("/proc/self/status")
        argv = ["members", "--owner", OWNER, "--registry-file", str(outside)]
        with (
            mock.patch.dict(os.environ, {"RUNNER_TEMP": ""}),
            mock.patch(
                "l9_release.runner.tempfile.gettempdir", return_value="/nonexistent-tmp"
            ),
            mock.patch(
                "l9_release.runner.pathlib.Path.cwd",
                return_value=pathlib.Path("/nonexistent-cwd"),
            ),
            self.assertRaisesRegex(ReleaseRefused, "outside the working and temp"),
        ):
            run(argv)

    def test_member_names_are_validated(self) -> None:
        with self.assertRaises(ReleaseRefused):
            run(
                ["discover", "--owner", OWNER, "--members", "ok,../etc"],
                transport=FakeOrgApi(),
            )


if __name__ == "__main__":
    unittest.main()

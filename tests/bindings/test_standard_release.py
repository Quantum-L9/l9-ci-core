"""The standing admission of the standard release workflow (standard_release.py).

Discovery, derive, narrowing and the census must answer alike: a pin the census
calls managed but no binding moves would go stale in silence.
"""

from __future__ import annotations

import base64
import pathlib
import sys
import tempfile
import unittest
import unittest.mock
from typing import Any

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import (  # noqa: E402
    census,
    converge,
    core_ref,
    defaults,
    model,
    standard_release,
)

NEW = "Quantum-L9/a-new-service"
EXCEPTED = "Quantum-L9/igorbot"
WORKFLOW = ".github/workflows/l9-release.yml"
ANALYZE = ".github/workflows/analyze-semgrep.yml"
CONTAINER = ".github/actions/container-release"
INSTALLER = ".github/actions/install-consumer-ci"
PIN = "a" * 40
TARGET = "b" * 40


def workflow(*pins: tuple[str, str]) -> str:
    lines = ["name: L9 Release", "jobs:", "  release:", "    steps:"]
    lines += [f"      - uses: Quantum-L9/l9-ci-core/{s}@{ref}" for s, ref in pins]
    return "\n".join([*lines, "      - uses: actions/checkout@v4", ""])


STANDARD = workflow((ANALYZE, PIN), (CONTAINER, PIN))
#: Every file the rule must refuse although its name is right.
UNFIT = {
    "another Core surface": workflow((ANALYZE, PIN), (INSTALLER, PIN)),
    "a floating pin": workflow((ANALYZE, PIN), (CONTAINER, "v2")),
    "no Core pin": workflow(),
}


class Case(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = pathlib.Path(directory.name)
        (self.work / ".github" / "workflows").mkdir(parents=True)

    def write(self, text: str, file: str = WORKFLOW) -> None:
        (self.work / file).write_text(text, encoding="utf-8")

    def derived(self, consumer: str) -> list[str | None]:
        return [
            binding.file
            for binding in defaults.derive(consumer, self.work)
            if binding.klass == model.CORE_REF
        ]

    def classes(self, consumer: str, text: str, file: str = WORKFLOW) -> set[str]:
        """The census class of each Core pin, through ``census.run`` itself."""

        def read(url: str, token: str) -> tuple[int, Any]:
            if "/orgs/" in url:
                return 200, [{"full_name": consumer, "archived": False}]
            if url.endswith("/contents/.github/workflows"):
                name = file.rsplit("/", 1)[1]
                return 200, [{"type": "file", "name": name, "path": file, "size": 1}]
            content = base64.b64encode(text.encode()).decode()
            return 200, {"encoding": "base64", "content": content}

        document: Any = census.run(
            "Quantum-L9", "t", read, census.Admissions.load(), None
        )
        return {entry["class"] for entry in document["references"]}


class AdmissionTests(Case):
    def test_a_new_service_is_derived_permitted_managed_and_moved(self) -> None:
        self.write(STANDARD)
        self.assertEqual([WORKFLOW], self.derived(NEW))
        [binding] = defaults.derive(NEW, self.work)
        surfaces = core_ref.narrowing(NEW, binding)
        self.assertEqual((ANALYZE, CONTAINER), surfaces)
        self.assertEqual(2, len(core_ref.edges(self.work, binding, surfaces)))
        self.assertEqual({census.MANAGED}, self.classes(NEW, STANDARD))
        self.assertEqual(2, core_ref.rewrite(self.work, binding, TARGET))
        moved = (self.work / WORKFLOW).read_text(encoding="utf-8")
        self.assertEqual(STANDARD.replace(PIN, TARGET), moved)

    def test_a_file_that_is_not_the_standard_shape_admits_none_of_its_pins(
        self,
    ) -> None:
        for label, text in UNFIT.items():
            with self.subTest(label):
                self.write(text)
                self.assertEqual([], self.derived(NEW))
                self.assertNotIn("core-ref", str(self.classes(NEW, text)))
        # The gate still turns red on the file that needs a decision.
        self.assertEqual(
            {census.UNEXPLAINED},
            self.classes(NEW, UNFIT["another Core surface"]),
        )

    def test_the_same_pins_in_another_file_are_not_admitted(self) -> None:
        other = ".github/workflows/ci.yml"
        self.write(STANDARD, other)
        self.assertEqual([], self.derived(NEW))
        self.assertEqual({census.UNEXPLAINED}, self.classes(NEW, STANDARD, other))

    def test_an_excepted_repository_stays_excepted(self) -> None:
        self.write(STANDARD)
        self.assertEqual([], self.derived(EXCEPTED))
        self.assertEqual({census.EXCEPTED}, self.classes(EXCEPTED, STANDARD))
        self.assertRefused(EXCEPTED)

    def test_a_foreign_owner_and_core_itself_are_never_admitted(self) -> None:
        self.write(STANDARD)
        for consumer in ("attacker/a-new-service", model.CORE_REPOSITORY):
            with self.subTest(consumer):
                self.assertEqual([], self.derived(consumer))
                self.assertRefused(consumer)

    def test_a_listed_pair_is_derived_once_and_keeps_its_entry(self) -> None:
        self.write(STANDARD)
        self.assertEqual([WORKFLOW], self.derived("Quantum-L9/l9-feedback-gateway"))
        self.assertFalse(
            census.Admissions.load().standard_file(
                "Quantum-L9/l9-feedback-gateway", WORKFLOW, STANDARD
            )
        )

    def test_a_symlinked_workflow_is_not_followed(self) -> None:
        target = self.work / "elsewhere.yml"
        target.write_text(STANDARD, encoding="utf-8")
        (self.work / WORKFLOW).symlink_to(target)
        self.assertEqual([], self.derived(NEW))

    def assertRefused(self, consumer: str) -> None:
        binding = unittest.mock.Mock(file=WORKFLOW, channel="v2", id="core")
        with self.assertRaises(core_ref.CoreRefError):
            core_ref.narrowing(consumer, binding)


class NightlyHostTests(Case):
    """The files through which another repository runs Core's nightlies (§113)."""

    HOSTED = tuple(rule.workflow for rule in standard_release.load_all()[1:])

    def test_the_release_plane_admits_each_file_for_the_workflow_of_its_name(
        self,
    ) -> None:
        callable_ = []
        for name in (
            "nightly-full-suite",
            "nightly-sink",
            "pr-failure-harvest",
            "core-nightly-feedback",
            "nightly-remediation-items",
        ):
            callable_.append(f".github/workflows/{name}.yml")
        self.assertEqual(tuple(callable_), self.HOSTED)
        for rule in standard_release.load_all()[1:]:
            with self.subTest(rule.workflow):
                self.assertEqual((rule.workflow,), rule.surfaces)
                text = (ROOT / rule.workflow).read_text(encoding="utf-8")
                self.assertIn("workflow_call", yaml.safe_load(text)[True])

    def test_each_file_is_derived_permitted_managed_and_moved(self) -> None:
        for file in self.HOSTED:
            with self.subTest(file):
                text = workflow((file, PIN))
                self.write(text, file)
                [binding] = [
                    b for b in defaults.derive(NEW, self.work) if b.file == file
                ]
                surfaces = core_ref.narrowing(NEW, binding)
                self.assertEqual((file,), surfaces)
                self.assertEqual(1, core_ref.rewrite(self.work, binding, TARGET))
                self.assertEqual({census.MANAGED}, self.classes(NEW, text, file))
        self.assertEqual(len(self.HOSTED), len(self.derived(NEW)))

    def test_another_surface_or_an_excepted_repository_is_not_admitted(self) -> None:
        file = self.HOSTED[0]
        self.write(workflow((self.HOSTED[1], PIN)), file)
        self.assertEqual([], self.derived(NEW))
        self.write(workflow((file, PIN)), file)
        self.assertEqual([], self.derived(EXCEPTED))

    def test_a_malformed_or_doubled_rule_fails(self) -> None:
        rule = {"workflow": self.HOSTED[0], "permitted_surfaces": [self.HOSTED[0]]}
        for raw in ({}, [], [{"workflow": self.HOSTED[0]}], [rule, rule]):
            channel = {"enabled": True, standard_release.HOST_KEY: raw}
            plane = {"core_release": {"optional_integration_channel": channel}}
            with self.subTest(raw=raw), self.assertRaises(core_ref.CoreRefError):
                standard_release.parse_all(plane, "p")


class DiscoveryTests(Case):
    def discover(
        self,
        text: str | None,
        consumer: str = NEW,
        file: str = WORKFLOW,
        **entry: Any,
    ) -> list[str]:
        def optional(url: str, token: str) -> tuple[int, Any]:
            if "/orgs/" in url:
                return 200, [{"full_name": consumer, **entry}]
            if url.endswith(f"/contents/{file}") and text is not None:
                content = base64.b64encode(text.encode()).decode()
                return 200, {"encoding": "base64", "content": content}
            return 404, {}

        with unittest.mock.patch.object(converge, "_optional", optional):
            return converge.discover("Quantum-L9", "t")

    def test_a_new_service_enters_the_run_without_an_entry(self) -> None:
        self.assertEqual([NEW], self.discover(STANDARD))

    def test_a_nightly_host_enters_the_run_without_an_entry(self) -> None:
        file = NightlyHostTests.HOSTED[1]
        self.assertEqual([NEW], self.discover(workflow((file, PIN)), file=file))
        self.assertEqual([], self.discover(STANDARD, file=file))

    def test_what_the_rule_refuses_does_not_enter(self) -> None:
        self.assertEqual([], self.discover(None))
        self.assertEqual([], self.discover(STANDARD, EXCEPTED))
        for label, text in UNFIT.items():
            with self.subTest(label):
                self.assertEqual([], self.discover(text))

    def test_an_archived_repository_gets_no_leg(self) -> None:
        self.assertEqual([], self.discover(STANDARD, archived=True))


class RuleTests(Case):
    def plane(self, rule: object, enabled: bool = True) -> dict[str, Any]:
        channel: dict[str, Any] = {"enabled": enabled, "consumers": []}
        if rule is not None:
            channel[standard_release.KEY] = rule
        return {"core_release": {"optional_integration_channel": channel}}

    def test_the_release_plane_states_exactly_the_decided_rule(self) -> None:
        self.assertEqual(
            standard_release.StandardRelease(WORKFLOW, (ANALYZE, CONTAINER)),
            standard_release.load(),
        )

    def test_no_rule_or_a_disabled_channel_admits_nothing(self) -> None:
        good = {"workflow": WORKFLOW, "permitted_surfaces": [ANALYZE]}
        self.assertIsNone(standard_release.parse(self.plane(None), "p"))
        self.assertIsNone(standard_release.parse(self.plane(good, False), "p"))

    def test_a_malformed_rule_fails_and_is_never_read_as_no_rule(self) -> None:
        for raw in (
            [],
            {"workflow": WORKFLOW},
            {"workflow": "", "permitted_surfaces": [ANALYZE]},
            {"workflow": WORKFLOW, "permitted_surfaces": []},
            {"workflow": WORKFLOW, "permitted_surfaces": [ANALYZE], "org": "x"},
        ):
            with self.subTest(raw=raw), self.assertRaises(core_ref.CoreRefError):
                standard_release.parse(self.plane(raw), "p")
        broken = self.work / "plane.yaml"
        broken.write_text(yaml.safe_dump({"core_release": {}}), encoding="utf-8")
        with self.assertRaises(core_ref.CoreRefError):
            standard_release.load(broken)
        with self.assertRaises(defaults.DefaultsInvalid):
            defaults.derive(NEW, self.work, plane=broken)


if __name__ == "__main__":
    unittest.main()

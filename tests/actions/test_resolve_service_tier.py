"""The dormant service-tier resolver (AGENTS.md §54, #377 option A).

The resolver derives the pull-request service tier from the consumer's
admitted deep entry point at the pull request's base revision. Core holds no
copy of the pins. ``tests/fixtures/service-tier/ceg-deep-plan.yml`` is a copy
of Cognitive.Engine.Graphs ``.github/workflows/deep-plan.yml`` at ``2acde353``,
used as test input only (the resolver never reads it). One edit: the test DSN
``PACKET_STORE_TEST_DSN`` carries no password, so the Core gitleaks rule
``l9-postgres-url-password`` has nothing to match.
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
ACTION = ROOT / ".github" / "actions" / "resolve-service-tier"
FIXTURE = ROOT / "tests" / "fixtures" / "service-tier" / "ceg-deep-plan.yml"
ENTRYPOINT = ".github/workflows/deep-plan.yml"
CEG = "Quantum-L9/Cognitive.Engine.Graphs"

spec = importlib.util.spec_from_file_location(
    "resolve_service_tier", ACTION / "service_tier.py"
)
assert spec is not None and spec.loader is not None
tier = importlib.util.module_from_spec(spec)
sys.modules["resolve_service_tier"] = tier
spec.loader.exec_module(tier)

GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}


def git(root: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        env=GIT_ENV,
    ).stdout.strip()


def consumer(workflow: str) -> tuple[pathlib.Path, str]:
    """A git consumer whose entry point is ``workflow``; returns (root, sha)."""

    root = pathlib.Path(tempfile.mkdtemp(prefix="l9-service-tier-"))
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "tests@example.com")
    git(root, "config", "user.name", "Tests")
    return root, commit(root, workflow)


def commit(root: pathlib.Path, workflow: str) -> str:
    path = root / ENTRYPOINT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(workflow, encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "entry point")
    return git(root, "rev-parse", "HEAD")


def minimal(
    services: str, env: str = '          CEG_REQUIRE_INTEGRATION: "1"\n'
) -> str:
    return (
        "on:\n  workflow_dispatch:\njobs:\n  deep:\n    runs-on: ubuntu-latest\n"
        "    services:\n" + services + "    steps:\n      - name: Run\n"
        "        env:\n" + env + "        run: make test-deep\n"
    )


NEO4J = (
    "      neo4j:\n"
    "        image: neo4j:5.18-enterprise@sha256:" + "a" * 64 + "\n"
    "        ports:\n          - 7687:7687\n"
)


class ResolveServiceTierTests(unittest.TestCase):
    def test_no_admitted_repository_resolves_nothing(self) -> None:
        root, sha = consumer(FIXTURE.read_text(encoding="utf-8"))
        self.assertIsNone(tier.resolve("Quantum-L9/not-admitted", root, sha))
        values = tier.outputs(None)
        self.assertEqual("false", values["admitted"])
        for name in tier.SERVICE_IDS:
            # An empty image is "the service will not start" (workflow syntax).
            self.assertEqual("", values[f"{name}-image"])
            self.assertEqual("[]", values[f"{name}-ports"])
        self.assertEqual("{}", values["env"])

    def test_admitted_repository_matches_the_entry_point_byte_for_byte(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        root, sha = consumer(text)
        resolved = tier.resolve(CEG, root, sha)
        assert resolved is not None
        self.assertEqual(ENTRYPOINT, resolved.entrypoint)
        self.assertEqual("ceg-deep/v1", resolved.contract)
        job = yaml.load(text, Loader=yaml.BaseLoader)["jobs"]["deep"]
        expected = {
            name: {
                "image": body["image"],
                "ports": body.get("ports", []),
                "options": body.get("options", ""),
                "env": body.get("env", {}),
            }
            for name, body in job["services"].items()
        }
        self.assertEqual(expected, resolved.services)
        step = next(s for s in job["steps"] if s.get("run") == "make test-deep")
        self.assertEqual(step["env"], resolved.env)
        # Literally the committed bytes, not a re-rendering.
        for body in resolved.services.values():
            self.assertIn(f"image: {body['image']}\n", text)
            for port in body["ports"]:
                self.assertIn(f"- {port}\n", text)
        for key, value in resolved.env.items():
            self.assertTrue(
                re.search(rf"(?m)^\s+{key}: \"?{re.escape(value)}\"?$", text), key
            )
        self.assertEqual("7687:7687", resolved.services["neo4j"]["ports"][0])
        self.assertEqual("1", resolved.env["CEG_REQUIRE_INTEGRATION"])
        values = tier.outputs(resolved)
        self.assertEqual("true", values["admitted"])
        self.assertEqual(expected["neo4j"]["image"], values["neo4j-image"])
        self.assertEqual(
            expected["postgres"]["ports"], json.loads(values["postgres-ports"])
        )
        self.assertEqual(step["env"], json.loads(values["env"]))

    def test_reads_the_base_revision_not_the_head(self) -> None:
        root, base = consumer(minimal(NEO4J))
        commit(root, minimal(NEO4J.replace("a" * 64, "b" * 64)))
        resolved = tier.resolve(CEG, root, base)
        assert resolved is not None
        self.assertTrue(resolved.services["neo4j"]["image"].endswith("a" * 64))

    def test_a_service_the_entry_point_omits_does_not_start(self) -> None:
        root, sha = consumer(minimal(NEO4J))
        values = tier.outputs(tier.resolve(CEG, root, sha))
        self.assertEqual("", values["postgres-image"])
        self.assertNotEqual("", values["neo4j-image"])

    def test_unpinned_images_are_refused(self) -> None:
        for image in (
            "neo4j:5.18-enterprise",
            "neo4j",
            "neo4j@sha256:abc",
            "neo4j:latest",
        ):
            with self.subTest(image=image):
                root, sha = consumer(minimal(f"      neo4j:\n        image: {image}\n"))
                with self.assertRaisesRegex(
                    tier.ServiceTierError, "not pinned by @sha256"
                ):
                    tier.resolve(CEG, root, sha)

    def test_refused_shapes(self) -> None:
        cases = {
            "unsupported key": minimal(NEO4J + "        volumes:\n          - /x:/x\n"),
            "service id": minimal(
                NEO4J + "      redis:\n        image: redis@sha256:" + "c" * 64 + "\n"
            ),
            "expression": minimal(NEO4J, "          TOKEN: ${{ secrets.X }}\n"),
            "exactly one job with services": minimal(NEO4J).replace(
                "jobs:\n",
                "jobs:\n  other:\n    runs-on: x\n    services:\n"
                + NEO4J
                + "    steps: []\n",
                1,
            ),
            "make test-deep": minimal(NEO4J).replace("make test-deep", "make test"),
        }
        for reason, workflow in cases.items():
            with self.subTest(reason=reason):
                root, sha = consumer(workflow)
                with self.assertRaisesRegex(tier.ServiceTierError, reason):
                    tier.resolve(CEG, root, sha)

    def test_base_and_repository_must_be_exact(self) -> None:
        root, sha = consumer(minimal(NEO4J))
        with self.assertRaisesRegex(tier.ServiceTierError, "full commit id"):
            tier.resolve(CEG, root, sha[:12])
        with self.assertRaisesRegex(tier.ServiceTierError, "owner/name"):
            tier.resolve("Cognitive.Engine.Graphs", root, sha)

    def test_main_writes_step_outputs(self) -> None:
        root, sha = consumer(minimal(NEO4J))
        with tempfile.NamedTemporaryFile("r", delete=False) as handle:
            output = handle.name
        environ = {
            "L9_REPOSITORY_WORKSPACE": str(root),
            "L9_REPOSITORY_IDENTITY": CEG,
            "L9_SERVICE_TIER_BASE": sha,
            "GITHUB_OUTPUT": output,
        }
        saved = {key: os.environ.get(key) for key in environ}
        os.environ.update(environ)
        try:
            self.assertEqual(0, tier.main(["--resolve"]))
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        lines = parse_outputs(pathlib.Path(output).read_text())
        self.assertEqual("true", lines["admitted"])
        self.assertEqual("", lines["postgres-image"])

    def test_multiline_options_stay_one_output(self) -> None:
        literal = NEO4J + (
            "        options: |\n"
            "          --health-cmd \"cypher-shell 'RETURN 1'\"\n"
            "          --health-retries 30\n"
        )
        root, sha = consumer(minimal(literal))
        values = tier.outputs(tier.resolve(CEG, root, sha))
        self.assertIn("\n", values["neo4j-options"])
        parsed = parse_outputs(tier.render_outputs(values))
        self.assertEqual(values, parsed)

    def test_a_value_holding_its_delimiter_is_refused(self) -> None:
        with self.assertRaisesRegex(tier.ServiceTierError, "delimiter"):
            tier.render_outputs({"env": "a\nL9_ENV_EOF\nb"})


def parse_outputs(text: str) -> dict[str, str]:
    """GitHub's GITHUB_OUTPUT reading of ``name<<DELIM`` records."""

    values: dict[str, str] = {}
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        name, _, delimiter = lines[index].partition("<<")
        end = lines.index(delimiter, index + 1)
        values[name] = "\n".join(lines[index + 1 : end])
        index = end + 1
    return values


class ActionProvisioningTests(unittest.TestCase):
    """The action installs Core's PyYAML pin; it never imports a runner package."""

    def test_pyyaml_comes_from_the_core_pin_in_its_own_environment(self) -> None:
        action = (ACTION / "action.yml").read_text(encoding="utf-8")
        pins = (ROOT / "requirements-ci.txt").read_text(encoding="utf-8")
        self.assertRegex(pins, r"(?m)^PyYAML==[0-9.]+$")
        self.assertIn("grep -E '^PyYAML==", action)
        self.assertIn('"${GITHUB_ACTION_PATH}/../../../requirements-ci.txt"', action)
        self.assertIn('python3 -m venv "${venv}"', action)
        self.assertIn("--only-binary :all:", action)
        self.assertIn(
            '"${venv}/bin/python" "${GITHUB_ACTION_PATH}/service_tier.py"', action
        )
        self.assertNotRegex(action, r"(?m)^\s*python3 \S*service_tier\.py")
        self.assertTrue((ACTION.parents[2] / "requirements-ci.txt").is_file())


class DormancyTests(unittest.TestCase):
    """No workflow references the resolver until the activation PR (docs/ACTIVATION.md)."""

    def test_no_workflow_or_action_references_the_resolver(self) -> None:
        referencing = [
            str(path.relative_to(ROOT))
            for path in (ROOT / ".github").rglob("*")
            if path.is_file()
            and path.suffix in {".yml", ".yaml"}
            and ACTION not in path.parents
            and "resolve-service-tier" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual([], referencing)

    def test_org_ci_has_no_services_job(self) -> None:
        jobs = yaml.safe_load((ROOT / ".github/workflows/org-ci.yml").read_text())[
            "jobs"
        ]
        self.assertFalse([name for name, job in jobs.items() if "services" in job])
        self.assertNotIn(
            "Services (central Core)", {job.get("name") for job in jobs.values()}
        )


if __name__ == "__main__":
    unittest.main()

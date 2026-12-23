"""Organization binding defaults (MC-A414).

Core's policy (``.l9/binding-defaults.yaml``) derives a consumer's bindings
from its own checkout, so a consumer needs no ``.l9/bindings.yaml``. What these
tests hold:

* core-ref is derived only for a (repository, workflow) pair Core's release
  plane admits, only when that workflow exists, never auto-merged, and always
  core-qualified;
* a library binding is derived only when the consumer's lock resolves the
  package, never for the producer itself;
* a declared binding wins (same id or same edge), ``defaults.opt_out`` drops a
  derived one, and every existing declared consumer resolves exactly as before;
* malformed policy or an unreadable lock fails closed;
* discovery widens to policy-covered repositories and still fails closed.
"""

from __future__ import annotations

import contextlib
import io
import pathlib
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import apply as writer  # noqa: E402
from l9_bindings import converge, core_ref, defaults, model  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "consumer-bindings"
STATE = "Quantum-L9/l9-state"
GATE = "Quantum-L9/Constellation.Gate"
MEMORY = "Quantum-L9/l9-graphiti-memory"
TEMPLATE = "Quantum-L9/l9-repo-template"
RELEASE = ".github/workflows/l9-release.yml"
GATE_SDK_LOCK = """version = 1
requires-python = ">=3.12"

[[package]]
name = "constellation-node-sdk"
version = "1.3.4"
source = { git = "https://github.com/Quantum-L9/Gate_SDK.git?tag=v1#5c1cfc2049b7d8d762d6a08289b465929d6f732e" }
"""
MEMORY_LOCK = """version = 1

[[package]]
name = "l9-graphite-memory"
version = "3.4.10"
source = { registry = "https://pypi.org/simple" }
"""
UNRELATED_LOCK = """version = 1

[[package]]
name = "pyyaml"
version = "6.0.2"
source = { registry = "https://pypi.org/simple" }
"""


def workspace(files: dict[str, str]) -> pathlib.Path:
    root = pathlib.Path(tempfile.mkdtemp(prefix="l9-defaults-"))
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def declared(document: dict) -> str:
    return yaml.safe_dump(document, sort_keys=False)


class PolicyTests(unittest.TestCase):
    def test_the_shipped_policy_loads_and_names_the_two_libraries(self) -> None:
        policy = defaults.load_policy()
        self.assertEqual("v2", policy.core_ref_channel)
        self.assertEqual(
            {
                ("gate-sdk", "Quantum-L9/Gate_SDK", "v1", "constellation-node-sdk"),
                ("graphite-memory", MEMORY, "v3", "l9-graphite-memory"),
            },
            {
                (lib.id, lib.producer, lib.channel, lib.package)
                for lib in policy.libraries
            },
        )

    def test_malformed_policy_fails_closed(self) -> None:
        good = yaml.safe_load(defaults.POLICY.read_text(encoding="utf-8"))
        cases = {
            "wrong schema": {**good, "schema": "l9.binding-defaults/v0"},
            "unknown key": {**good, "select": "main"},
            "core_ref extra key": {
                **good,
                "core_ref": {**good["core_ref"], "ref": "x"},
            },
            "library missing refresh": {
                **good,
                "libraries": [
                    {k: v for k, v in good["libraries"][0].items() if k != "refresh"}
                ],
            },
            "refresh without package": {
                **good,
                "libraries": [{**good["libraries"][0], "refresh": "uv lock"}],
            },
            "duplicate id": {**good, "libraries": [good["libraries"][0]] * 2},
        }
        for name, document in cases.items():
            with self.subTest(name):
                path = workspace({"p.yaml": yaml.safe_dump(document)}) / "p.yaml"
                with self.assertRaises(defaults.DefaultsInvalid):
                    defaults.load_policy(path)
        with self.assertRaises(defaults.DefaultsInvalid):
            defaults.load_policy(pathlib.Path("/nonexistent/binding-defaults.yaml"))


class CoreRefDerivationTests(unittest.TestCase):
    def test_a_listed_workflow_derives_one_default_auto_merged_core_ref(self) -> None:
        work = workspace({RELEASE: "jobs: {}\n"})
        bindings = defaults.resolve(STATE, work)
        assert bindings is not None
        self.assertEqual(STATE, bindings.consumer)
        (binding,) = bindings.bindings
        self.assertEqual("core-l9-release", binding.id)
        self.assertEqual(model.CORE_REF, binding.klass)
        self.assertEqual(RELEASE, binding.file)
        self.assertEqual(model.CORE_REPOSITORY, binding.producer)
        self.assertEqual("v2", binding.channel)
        self.assertIs(True, binding.policy.auto_merge)  # MC-A545 default
        assert binding.version_source is not None
        self.assertEqual(model.CORE_QUALIFIED, binding.version_source.kind)

    def test_a_listed_workflow_that_is_absent_derives_nothing(self) -> None:
        # l9-state's build proof is admitted before the workflow exists.
        self.assertIsNone(defaults.resolve(STATE, workspace({})))

    def test_an_unlisted_repository_derives_no_core_ref(self) -> None:
        work = workspace({RELEASE: "jobs: {}\n"})
        self.assertIsNone(defaults.resolve("Quantum-L9/Website-Bot", work))

    def test_each_listed_workflow_derives_its_own_binding(self) -> None:
        work = workspace(
            {
                ".github/workflows/binding-schedule.yml": "jobs: {}\n",
                ".github/workflows/release-schedule.yml": "jobs: {}\n",
            }
        )
        bindings = defaults.resolve(TEMPLATE, work)
        assert bindings is not None
        self.assertEqual(
            ["core-binding-schedule", "core-release-schedule"],
            [binding.id for binding in bindings.bindings],
        )

    def test_the_settings_caller_derives_a_default_auto_merged_core_ref(self) -> None:
        # MC-A487: settings-apply.yml is the template's third engine caller.
        work = workspace(
            {
                ".github/workflows/binding-schedule.yml": "jobs: {}\n",
                ".github/workflows/release-schedule.yml": "jobs: {}\n",
                ".github/workflows/settings-apply.yml": "jobs: {}\n",
            }
        )
        bindings = defaults.resolve(TEMPLATE, work)
        assert bindings is not None
        self.assertEqual(
            ["core-binding-schedule", "core-release-schedule", "core-settings-apply"],
            [binding.id for binding in bindings.bindings],
        )
        self.assertEqual(
            [True, True, True],  # MC-A545 default
            [binding.policy.auto_merge for binding in bindings.bindings],
        )

    def test_the_engines_derive_one_never_auto_merged_core_ref(self) -> None:
        # MC-A487: Cognitive.Engine.Graphs and Enrichment.Inference.Engine.
        for consumer in (
            "Quantum-L9/Cognitive.Engine.Graphs",
            "Quantum-L9/Enrichment.Inference.Engine",
        ):
            with self.subTest(consumer=consumer):
                self.assertIn(consumer, defaults.release_plane_repositories())
                bindings = defaults.resolve(
                    consumer, workspace({RELEASE: "jobs: {}\n"})
                )
                assert bindings is not None
                (binding,) = bindings.bindings
                self.assertEqual(
                    ("core-l9-release", RELEASE), (binding.id, binding.file)
                )
                self.assertEqual(model.CORE_REF, binding.klass)
                self.assertIs(True, binding.policy.auto_merge)  # MC-A545 default
                assert binding.version_source is not None
                self.assertEqual(model.CORE_QUALIFIED, binding.version_source.kind)


class LibraryDerivationTests(unittest.TestCase):
    def test_a_lock_that_resolves_the_package_derives_the_library(self) -> None:
        for lock, expected in (
            (GATE_SDK_LOCK, ("gate-sdk", "Quantum-L9/Gate_SDK", "v1")),
            (MEMORY_LOCK, ("graphite-memory", MEMORY, "v3")),
        ):
            with self.subTest(expected[0]):
                bindings = defaults.resolve(
                    "Quantum-L9/L9-Ops-MCP", workspace({"uv.lock": lock})
                )
                assert bindings is not None
                (binding,) = bindings.bindings
                derived = (binding.id, binding.producer, binding.channel)
                self.assertEqual(expected, derived)
                self.assertEqual("library", binding.klass)
                self.assertEqual("uv.lock", binding.lock)
                self.assertIs(True, binding.policy.auto_merge)  # MC-A545 default

    def test_a_lock_without_the_package_or_no_lock_derives_nothing(self) -> None:
        for files in ({"uv.lock": UNRELATED_LOCK}, {}):
            with self.subTest(files=sorted(files)):
                self.assertIsNone(
                    defaults.resolve("Quantum-L9/L9-Ops-MCP", workspace(files))
                )

    def test_a_producer_never_binds_to_itself(self) -> None:
        work = workspace({"uv.lock": MEMORY_LOCK})
        self.assertIsNone(defaults.resolve(MEMORY, work))

    def test_an_unreadable_lock_fails_closed(self) -> None:
        work = workspace({"uv.lock": "this is not toml ["})
        with self.assertRaises(defaults.DefaultsInvalid):
            defaults.resolve("Quantum-L9/L9-Ops-MCP", work)


class OverrideTests(unittest.TestCase):
    def test_a_declared_binding_for_the_same_edge_replaces_the_default(self) -> None:
        # Constellation.Gate declares `core` on l9-release.yml and `gate-sdk`
        # on its own lock; neither default is added beside them.
        text = (FIXTURES / "Constellation.Gate.bindings.yaml").read_text(
            encoding="utf-8"
        )
        document = yaml.safe_load(text)
        document["bindings"].append(
            {
                "id": "core",
                "producer": model.CORE_REPOSITORY,
                "channel": "v2",
                "class": model.CORE_REF,
                "file": RELEASE,
                "version_source": {"kind": model.CORE_QUALIFIED},
            }
        )
        work = workspace(
            {
                ".l9/bindings.yaml": declared(document),
                RELEASE: "jobs: {}\n",
                "uv.lock": GATE_SDK_LOCK,
            }
        )
        bindings = defaults.resolve(GATE, work)
        assert bindings is not None
        self.assertEqual(
            [binding.id for binding in model.parse(document).bindings],
            [binding.id for binding in bindings.bindings],
        )

    def test_a_declared_contract_coupled_to_the_package_replaces_the_default(
        self,
    ) -> None:
        # Cursor-Governance declares `memory` as a contract on its pin file,
        # coupled to uv.lock / l9-graphite-memory (fixture: CG main 6067eef5,
        # .l9/bindings.yaml at 0906e0f4). Run 49703913803 derived the
        # graphite-memory library default beside it: two writers of one lock
        # entry, and the second blocked. The declared contract owns the edge.
        text = (FIXTURES / "Cursor-Governance.coupled-memory.bindings.yaml").read_text(
            encoding="utf-8"
        )
        work = workspace({".l9/bindings.yaml": text, "uv.lock": MEMORY_LOCK})
        bindings = defaults.resolve("Quantum-L9/Cursor-Governance", work)
        assert bindings is not None
        self.assertEqual(
            [binding.id for binding in model.parse(yaml.safe_load(text)).bindings],
            [binding.id for binding in bindings.bindings],
        )
        self.assertNotIn("graphite-memory", [b.id for b in bindings.bindings])

    def test_a_contract_without_a_package_leaves_the_library_default(self) -> None:
        document = yaml.safe_load(
            (FIXTURES / "Cursor-Governance.coupled-memory.bindings.yaml").read_text(
                encoding="utf-8"
            )
        )
        for binding in document["bindings"]:
            for key in ("lock", "package", "refresh"):
                binding.pop(key, None)
        work = workspace(
            {".l9/bindings.yaml": declared(document), "uv.lock": MEMORY_LOCK}
        )
        bindings = defaults.resolve("Quantum-L9/Cursor-Governance", work)
        assert bindings is not None
        self.assertIn("graphite-memory", [b.id for b in bindings.bindings])

    def test_opt_out_drops_a_derived_binding(self) -> None:
        work = workspace(
            {
                ".l9/bindings.yaml": declared(
                    {
                        "schema": model.SCHEMA,
                        "consumer": "Quantum-L9/L9-Ops-MCP",
                        "defaults": {"opt_out": ["gate-sdk"]},
                    }
                ),
                "uv.lock": GATE_SDK_LOCK,
            }
        )
        self.assertIsNone(defaults.resolve("Quantum-L9/L9-Ops-MCP", work))

    def test_opting_out_of_a_declared_id_is_invalid(self) -> None:
        fixture = yaml.safe_load(
            (FIXTURES / "Constellation.Gate.bindings.yaml").read_text(encoding="utf-8")
        )
        fixture["defaults"] = {"opt_out": [fixture["bindings"][0]["id"]]}
        work = workspace({".l9/bindings.yaml": declared(fixture)})
        with self.assertRaisesRegex(
            model.BindingsInvalid, "both declares and opts out"
        ):
            defaults.resolve(GATE, work)

    def test_a_declared_file_for_another_consumer_is_invalid(self) -> None:
        work = workspace(
            {
                ".l9/bindings.yaml": (
                    FIXTURES / "Constellation.Gate.bindings.yaml"
                ).read_text(encoding="utf-8")
            }
        )
        with self.assertRaisesRegex(model.BindingsInvalid, "names consumer"):
            defaults.resolve(STATE, work)

    def test_existing_declared_consumers_resolve_exactly_as_declared(self) -> None:
        for fixture in sorted(FIXTURES.glob("*.bindings.yaml")):
            with self.subTest(fixture.name):
                work = workspace(
                    {".l9/bindings.yaml": fixture.read_text(encoding="utf-8")}
                )
                loaded = model.load(work)
                assert loaded is not None
                self.assertEqual(loaded, defaults.resolve(None, work))
                self.assertEqual(loaded, defaults.resolve(loaded.consumer, work))


class IsolationOverrideTests(unittest.TestCase):
    """BINDING-ISOLATE: a rejected declared binding holds the default it may
    override; it never lets that default converge in its place."""

    def _work(self, entry: dict) -> pathlib.Path:
        document = {
            "schema": model.SCHEMA,
            "consumer": "Quantum-L9/L9-Ops-MCP",
            "bindings": [entry],
        }
        return workspace(
            {".l9/bindings.yaml": declared(document), "uv.lock": GATE_SDK_LOCK}
        )

    def test_a_rejected_override_holds_the_default_by_producer(self) -> None:
        work = self._work(
            {
                "id": "my-sdk",
                "producer": "Quantum-L9/Gate_SDK",
                "channel": "v1",
                "class": "library",
                "lock": "uv.lock",
                "package": "constellation-node-sdk",
                "refresh": "uv lock --upgrade-package {package}",
                "future_key": True,
            }
        )
        bindings = defaults.resolve(None, work)
        assert bindings is not None
        self.assertEqual((), bindings.bindings)
        self.assertEqual(
            ["my-sdk", "gate-sdk"], [entry.id for entry in bindings.rejected]
        )
        self.assertIn("is held", bindings.rejected[1].reason)

    def test_a_rejected_override_holds_the_default_by_id(self) -> None:
        work = self._work({"id": "gate-sdk", "future_key": True})
        bindings = defaults.resolve(None, work)
        assert bindings is not None
        self.assertEqual((), bindings.bindings)
        self.assertEqual(
            ["gate-sdk", "gate-sdk"], [entry.id for entry in bindings.rejected]
        )

    def test_an_unrelated_rejected_binding_leaves_the_default_converging(
        self,
    ) -> None:
        work = self._work(
            {"id": "other", "producer": "Quantum-L9/elsewhere", "future_key": 1}
        )
        bindings = defaults.resolve(None, work)
        assert bindings is not None
        self.assertEqual(["gate-sdk"], [binding.id for binding in bindings.bindings])
        self.assertEqual(["other"], [entry.id for entry in bindings.rejected])

    def test_opting_out_of_a_rejected_id_is_invalid(self) -> None:
        document = {
            "schema": model.SCHEMA,
            "consumer": "Quantum-L9/L9-Ops-MCP",
            "bindings": [{"id": "gate-sdk", "future_key": True}],
            "defaults": {"opt_out": ["gate-sdk"]},
        }
        work = workspace({".l9/bindings.yaml": declared(document)})
        with self.assertRaisesRegex(model.BindingsInvalid, "opts out"):
            defaults.resolve(None, work)


class ModelOptOutTests(unittest.TestCase):
    def test_opt_out_shape_is_closed(self) -> None:
        base = {"schema": model.SCHEMA, "consumer": STATE}
        for name, value in {
            "not a mapping": ["gate-sdk"],
            "unknown key": {"opt_out": ["gate-sdk"], "extra": 1},
            "empty": {"opt_out": []},
            "not an id": {"opt_out": ["Gate SDK"]},
            "twice": {"opt_out": ["gate-sdk", "gate-sdk"]},
        }.items():
            with self.subTest(name), self.assertRaises(model.BindingsInvalid):
                model.parse({**base, "defaults": value})

    def test_a_file_with_neither_bindings_nor_opt_out_is_invalid(self) -> None:
        with self.assertRaisesRegex(model.BindingsInvalid, "at least one binding"):
            model.parse({"schema": model.SCHEMA, "consumer": STATE})


class SchemaParityTests(unittest.TestCase):
    """.l9/bindings.schema.json and the loader agree on `defaults`."""

    def test_schema_and_loader_agree(self) -> None:
        import json

        import jsonschema

        schema = json.loads(
            (ROOT / ".l9" / "bindings.schema.json").read_text(encoding="utf-8")
        )
        validator = jsonschema.validators.validator_for(schema)(schema)
        base = {"schema": model.SCHEMA, "consumer": STATE}
        binding = yaml.safe_load(
            (FIXTURES / "Constellation.Gate.bindings.yaml").read_text(encoding="utf-8")
        )["bindings"][0]
        cases = {
            "opt-out only": ({**base, "defaults": {"opt_out": ["gate-sdk"]}}, True),
            "bindings and opt-out": (
                {**base, "bindings": [binding], "defaults": {"opt_out": ["x"]}},
                True,
            ),
            "neither": (base, False),
            "empty bindings": ({**base, "bindings": []}, False),
            "empty opt-out": ({**base, "defaults": {"opt_out": []}}, False),
            "extra defaults key": (
                {**base, "defaults": {"opt_out": ["x"], "all": True}},
                False,
            ),
        }
        for name, (document, valid) in cases.items():
            with self.subTest(name):
                self.assertEqual(valid, validator.is_valid(document))
                if valid:
                    model.parse(document)
                else:
                    with self.assertRaises(model.BindingsInvalid):
                        model.parse(document)


class CliTests(unittest.TestCase):
    def main(self, *arguments: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = converge.main(list(arguments))
        return code, out.getvalue()

    def test_validate_derives_for_a_consumer_without_a_file(self) -> None:
        work = workspace({RELEASE: "jobs: {}\n", "uv.lock": GATE_SDK_LOCK})
        code, out = self.main("--workspace", str(work), "--consumer", STATE, "validate")
        self.assertEqual(0, code)
        self.assertIn(f"2 declared for {STATE}", out)

    def test_no_consumer_and_no_file_derives_nothing(self) -> None:
        code, out = self.main("--workspace", str(workspace({})), "validate")
        self.assertEqual(0, code)
        self.assertIn("none declared or derived", out)


class DiscoveryTests(unittest.TestCase):
    def test_policy_covered_repositories_are_discovered(self) -> None:
        import base64

        locks = {
            "Quantum-L9/uses-sdk": GATE_SDK_LOCK,
            "Quantum-L9/unrelated": UNRELATED_LOCK,
            # The producer resolves its own package: never a consumer of itself.
            MEMORY: MEMORY_LOCK,
        }

        def optional(url: str, token: str) -> tuple[int, object]:
            if "/orgs/Quantum-L9/repos" in url:
                names = ["declares", "uses-sdk", "unrelated", "nothing"]
                return 200, [{"full_name": f"Quantum-L9/{n}"} for n in names] + [
                    {"full_name": STATE},
                    {"full_name": MEMORY},
                ]
            if url.endswith("/repos/Quantum-L9/declares/contents/.l9/bindings.yaml"):
                return 200, {}
            for repository, text in locks.items():
                if url.endswith(f"/repos/{repository}/contents/uv.lock"):
                    encoded = base64.b64encode(text.encode()).decode()
                    return 200, {"encoding": "base64", "content": encoded}
            return 404, {}

        with mock.patch.object(converge, "_optional", side_effect=optional):
            found = converge.discover("Quantum-L9", "token")
        # l9-graphiti-memory is listed for its release workflow (core-ref).
        self.assertEqual(
            ["Quantum-L9/declares", "Quantum-L9/uses-sdk", STATE, MEMORY], found
        )

    def test_an_unreadable_policy_fails_discovery(self) -> None:
        with (
            mock.patch.object(
                defaults, "load_policy", side_effect=defaults.DefaultsInvalid("x")
            ),
            self.assertRaisesRegex(writer.ApplyError, "organization defaults"),
        ):
            converge.discover("Quantum-L9", "token")


CORE_REF_FIXTURES = ROOT / "tests" / "fixtures" / "core-ref"
GATE_BEFORE = CORE_REF_FIXTURES / "gate-l9-release.before.yml"
GATE_PR133 = CORE_REF_FIXTURES / "gate-l9-release.pr133.yml"
QUALIFIED = "56575065666b833890b1a0930e910fd9cc36ab20"
MAIN = "26eefb366afb5391f254a967f65c99c68ade215f"


def git(cwd: pathlib.Path, *arguments: str) -> str:
    completed = subprocess.run(
        [
            "git",
            "-c",
            "user.name=Defaults Fixture",
            "-c",
            "user.email=defaults@l9.invalid",
            "-c",
            "commit.gpgsign=false",
            *arguments,
        ],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(f"git {arguments} failed: {completed.stderr}")
    return completed.stdout


class DerivedConvergeTests(unittest.TestCase):
    """A derived binding goes through the same gates as a declared one.

    Constellation.Gate's release workflow with NO .l9/bindings.yaml: the
    default core-ref binding proposes exactly Gate #133, in one PR on its own
    branch, never auto-merged, and a replay writes nothing.
    """

    BRANCH = f"l9/binding/core-l9-release/{QUALIFIED}"

    def setUp(self) -> None:
        base = pathlib.Path(tempfile.mkdtemp(prefix="l9-defaults-converge-"))
        self.origin = base / "origin.git"
        self.work = base / "gate"
        git(
            base, "init", "--quiet", "--bare", "--initial-branch=main", str(self.origin)
        )
        git(base, "init", "--quiet", "--initial-branch=main", str(self.work))
        git(self.work, "remote", "add", "origin", str(self.origin))
        (self.work / RELEASE).parent.mkdir(parents=True)
        (self.work / RELEASE).write_bytes(GATE_BEFORE.read_bytes())
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", "gate")
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")

    def converge(self) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        bindings = defaults.resolve(GATE, self.work)
        assert bindings is not None
        self.assertEqual(["core-l9-release"], [b.id for b in bindings.bindings])
        answer = mock.Mock(return_value=core_ref.Qualified(QUALIFIED, MAIN))
        pull = mock.Mock(return_value={"number": 137, "node_id": "PR_NODE"})
        merge = mock.Mock(return_value=(False, "required check(s) not green"))
        with (
            mock.patch.object(core_ref, "qualified_revision", answer),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
            mock.patch.object(converge, "_open_proposals", return_value=[]),
        ):
            verdicts = converge.converge(bindings, self.work, "token", dry_run=False)
        return verdicts, pull, merge

    def origin_branch(self) -> str | None:
        completed = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{self.BRANCH}"],
            cwd=self.origin,
            text=True,
            capture_output=True,
            check=False,
        )
        return completed.stdout.strip() or None

    def test_the_derived_binding_proposes_one_pr_and_never_merges(self) -> None:
        verdicts, pull, merge = self.converge()
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        tip = self.origin_branch()
        assert tip is not None
        self.assertEqual(
            [RELEASE], git(self.work, "diff", "--name-only", "main", tip).split()
        )
        shown = subprocess.run(
            ["git", "show", f"{tip}:{RELEASE}"],
            cwd=self.work,
            capture_output=True,
            check=True,
        ).stdout
        self.assertEqual(GATE_PR133.read_bytes(), shown)
        pull.assert_called_once()
        self.assertEqual(self.BRANCH, pull.call_args.args[2])
        merge.assert_not_called()

    def test_a_replay_writes_nothing(self) -> None:
        self.converge()
        first = self.origin_branch()
        fresh = pathlib.Path(tempfile.mkdtemp(prefix="l9-defaults-rerun-")) / "g"
        git(fresh.parent, "clone", "--quiet", str(self.origin), str(fresh))
        self.work = fresh
        with mock.patch.object(converge, "_open_pull", return_value={"number": 137}):
            verdicts, pull, merge = self.converge()
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        self.assertIn("nothing written", verdicts[0].detail)
        self.assertEqual(first, self.origin_branch())
        pull.assert_not_called()
        # MC-A545: a derived core-ref binding takes the default and its open
        # proposal is offered to the merge gate (not yet green here).
        merge.assert_called_once()
        self.assertEqual(137, merge.call_args.args[2])


if __name__ == "__main__":
    unittest.main()

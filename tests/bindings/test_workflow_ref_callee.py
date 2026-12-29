"""``workflow-ref`` without an input, and following the called file only.

The Governance caller (``governance.yml`` job ``pr``) calls Quantum-L9/.github's
``governance-pr.yml`` at a full SHA and passes no revision input. Following the
producer's branch head would move it on every ``.github`` merge, so its binding
uses ``version_source`` ``callee-last-change``. What these tests hold:

* without ``call.input`` only the ``uses:`` ref moves, byte-exactly, and a copy
  of the pin in ``with:`` blocks;
* the target is the last first-parent commit that changed the called file, read
  from a real git history, never the branch head;
* a pin at another commit where the file is the same object is converged;
* a callee the producer does not have blocks, and never becomes a move;
* delivery is a pull request although the organization delivers this class
  directly, and the engine merges it only on a green proof at the live head;
* Core admits one edge, with that source only; ``.github`` is held as a
  consumer, which does not stop it being a producer.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import converge, defaults, model, workflow_ref  # noqa: E402

CONSUMER = "Quantum-L9/l9-ci-debt-intelligence"
PRODUCER = "Quantum-L9/.github"
CALLER = ".github/workflows/governance.yml"
CALLEE = ".github/workflows/governance-pr.yml"
ISSUE = ".github/workflows/governance-issue.yml"
OLD = "4806492b203f8a701c6d32f1c16988b79636b0de"
NEW = "5" * 39 + "e"

PILOT = {
    "id": "governance-pr",
    "producer": PRODUCER,
    "channel": "v0",
    "class": "workflow-ref",
    "file": CALLER,
    "call": {"job": "pr", "workflow": CALLEE},
    "version_source": {"kind": "callee-last-change", "branch": "main"},
    "proof": CALLER,
    "policy": {"auto_merge": True, "requires_proof": True},
}


def caller(revision: str, issue: str | None = None, extra: str = "") -> str:
    """The pilot repository's governance.yml, reduced to its real shape."""
    return (
        "name: Governance\n"
        "on:\n"
        "  pull_request:\n    types: [opened, edited, synchronize]\n"
        "  issues:\n    types: [opened, edited, reopened]\n"
        "permissions: {}\n"
        "jobs:\n"
        "  pr:\n"
        "    if: github.event_name == 'pull_request'\n"
        "    permissions:\n      contents: read\n      pull-requests: write\n"
        f"    uses: {PRODUCER}/{CALLEE}@{revision}  # composer read token\n"
        f"{extra}"
        "    secrets:\n"
        "      L9_GITHUB_READ_TOKEN: ${{ secrets.L9_GITHUB_READ_TOKEN }}\n"
        "\n"
        "  issue:\n"
        "    if: github.event_name == 'issues'\n"
        f"    uses: {PRODUCER}/{ISSUE}@{issue or revision}  # composer read token\n"
    )


def document(*bindings: dict, consumer: str = CONSUMER) -> dict:
    return {"schema": "l9.bindings/v1", "consumer": consumer, "bindings": [*bindings]}


def parse(binding: dict, consumer: str = CONSUMER) -> model.Binding:
    return model.parse(document(binding, consumer=consumer)).bindings[0]


def git(cwd: pathlib.Path, *arguments: str) -> str:
    completed = subprocess.run(
        [
            "git",
            "-c",
            "user.name=Callee Fixture",
            "-c",
            "user.email=callee@l9.invalid",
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
    return completed.stdout.strip()


class Producer:
    """A real producer history; every commit's SHA is kept by its name."""

    def __init__(self, test: unittest.TestCase) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="l9-callee-"))
        test.addCleanup(shutil.rmtree, self.base, True)
        self.path = self.base / "producer"
        git(self.base, "init", "--quiet", "--initial-branch=main", "producer")
        git(self.path, "config", "uploadpack.allowFilter", "true")
        url = mock.PropertyMock(return_value=f"file://{self.path}")
        patcher = mock.patch.object(model.Binding, "producer_url", url)
        patcher.start()
        test.addCleanup(patcher.stop)

    def commit(self, **files: str | None) -> str:
        """Write ``callee`` and/or ``other``; None deletes. Returns the commit."""
        for name, text in files.items():
            path = self.path / {"callee": CALLEE, "other": "README.md"}[name]
            path.parent.mkdir(parents=True, exist_ok=True)
            if text is None:
                path.unlink()
            else:
                path.write_text(text, encoding="utf-8")
        git(self.path, "add", "--all")
        git(self.path, "commit", "--quiet", "--allow-empty", "-m", str(files))
        return git(self.path, "rev-parse", "HEAD")


class DeclarationTests(unittest.TestCase):
    REFUSALS = {
        "no branch": {**PILOT, "version_source": {"kind": "callee-last-change"}},
        "an extra source key": {
            **PILOT,
            "version_source": {**PILOT["version_source"], "field": "v"},  # type: ignore[dict-item]
        },
        "an empty input": {
            **PILOT,
            "call": {"job": "pr", "workflow": CALLEE, "input": ""},
        },
        "a null input": {
            **PILOT,
            "call": {"job": "pr", "workflow": CALLEE, "input": None},
        },
        "no workflow": {**PILOT, "call": {"job": "pr"}},
        "another class": {
            "id": "pin",
            "producer": PRODUCER,
            "channel": "v0",
            "class": "workflow-env",
            "form": "commit",
            "env": [{"file": CALLER, "key": "PIN"}],
            "version_source": PILOT["version_source"],
        },
    }

    @classmethod
    def setUpClass(cls) -> None:
        import jsonschema

        schema = json.loads(
            (ROOT / ".l9" / "bindings.schema.json").read_text(encoding="utf-8")
        )
        cls.validator = jsonschema.validators.validator_for(schema)(schema)

    def valid(self, binding: dict) -> bool:
        return not list(self.validator.iter_errors(document(binding)))

    def test_the_pilot_declaration_parses_and_passes_the_schema(self) -> None:
        binding = parse(PILOT)
        self.assertEqual(model.Call("pr", CALLEE, None), binding.call)
        assert binding.version_source is not None
        self.assertEqual("callee-last-change", binding.version_source.kind)
        self.assertEqual("main", binding.version_source.branch)
        self.assertTrue(self.valid(PILOT))

    def test_the_input_and_the_source_are_independent(self) -> None:
        paired = {**PILOT, "call": {**PILOT["call"], "input": "revision"}}  # type: ignore[dict-item]
        head = {
            **PILOT,
            "version_source": {"kind": "producer-head", "branch": "main"},
        }
        for binding in (paired, head):
            with self.subTest(binding=binding):
                parse(binding)
                self.assertTrue(self.valid(binding))

    def test_the_loader_and_the_schema_refuse_the_same(self) -> None:
        for name, binding in self.REFUSALS.items():
            with self.subTest(name):
                with self.assertRaises(model.BindingsInvalid):
                    parse(binding)
                self.assertFalse(self.valid(binding))


class AdmissionTests(unittest.TestCase):
    def policy(self, **entry: str) -> pathlib.Path:
        path = pathlib.Path(tempfile.mkdtemp()) / "policy.yaml"
        self.addCleanup(shutil.rmtree, path.parent, True)
        edge = {
            "consumer": CONSUMER,
            "file": CALLER,
            "job": "pr",
            "producer": PRODUCER,
            "workflow": CALLEE,
            **entry,
        }
        path.write_text(yaml.safe_dump({"workflow_refs": [edge]}), encoding="utf-8")
        return path

    def test_core_admits_the_pilot_edge_and_no_other_governance_caller(self) -> None:
        workflow_ref.admitted(CONSUMER, parse(PILOT))
        policy = yaml.safe_load(
            (ROOT / ".l9" / "binding-defaults.yaml").read_text(encoding="utf-8")
        )
        self.assertEqual(
            [
                {
                    "consumer": CONSUMER,
                    "file": CALLER,
                    "job": "pr",
                    "producer": PRODUCER,
                    "workflow": CALLEE,
                    "version_source": "callee-last-change",
                }
            ],
            [e for e in policy["workflow_refs"] if e["producer"] == PRODUCER],
        )

    def test_the_neighbouring_edges_are_refused(self) -> None:
        issue = {**PILOT, "call": {"job": "issue", "workflow": ISSUE}}
        for consumer, binding in (
            ("Quantum-L9/l9-ci-debt-resolver", PILOT),
            (CONSUMER, issue),
            (CONSUMER, {**PILOT, "call": {"job": "pr", "workflow": ISSUE}}),
            (CONSUMER, {**PILOT, "file": ".github/workflows/other.yml"}),
        ):
            with self.subTest(consumer=consumer, binding=binding):
                with self.assertRaisesRegex(
                    workflow_ref.WorkflowRefError, "not admitted"
                ):
                    workflow_ref.admitted(consumer, parse(binding))

    def test_the_edge_is_admitted_with_its_own_source_only(self) -> None:
        """A consumer cannot swap in the branch head and its direct delivery."""
        head = {**PILOT, "version_source": {"kind": "producer-head", "branch": "main"}}
        with self.assertRaisesRegex(
            workflow_ref.WorkflowRefError,
            "admitted by Core with version_source callee-last-change, not producer-head",
        ):
            workflow_ref.admitted(CONSUMER, parse(head))
        # An entry that names no source admits producer-head only, as always.
        plain = self.policy()
        workflow_ref.admitted(CONSUMER, parse(head), plain)
        with self.assertRaisesRegex(workflow_ref.WorkflowRefError, "producer-head"):
            workflow_ref.admitted(CONSUMER, parse(PILOT), plain)

    def test_an_unknown_source_in_the_policy_is_refused(self) -> None:
        with self.assertRaisesRegex(workflow_ref.WorkflowRefError, "must be a list"):
            workflow_ref.admitted(
                CONSUMER, parse(PILOT), self.policy(version_source="newest")
            )


class RewriteTests(unittest.TestCase):
    def workspace(self, text: str) -> pathlib.Path:
        root = pathlib.Path(tempfile.mkdtemp(prefix="l9-callee-consumer-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / CALLER).parent.mkdir(parents=True)
        (root / CALLER).write_bytes(text.encode("utf-8"))
        return root

    def test_only_the_ref_of_the_declared_job_moves(self) -> None:
        root = self.workspace(caller(OLD))
        self.assertEqual(1, workflow_ref.rewrite(root, parse(PILOT), NEW))
        # The issue job's pin of the other callee stays where it was.
        self.assertEqual(caller(NEW, OLD).encode(), (root / CALLER).read_bytes())
        self.assertEqual(0, workflow_ref.rewrite(root, parse(PILOT), NEW))

    def test_a_copy_of_the_pin_the_binding_does_not_name_blocks(self) -> None:
        text = caller(OLD, extra=f"    with:\n      revision: {OLD}\n")
        root = self.workspace(text)
        with self.assertRaisesRegex(
            workflow_ref.WorkflowRefError, r"with\.revision also holds"
        ):
            workflow_ref.rewrite(root, parse(PILOT), NEW)
        self.assertEqual(text.encode(), (root / CALLER).read_bytes())

    def test_other_inputs_do_not_matter(self) -> None:
        strict = "    with:\n      strict: true\n"
        root = self.workspace(caller(OLD, extra=strict))
        self.assertEqual(1, workflow_ref.rewrite(root, parse(PILOT), NEW))
        self.assertEqual(
            caller(NEW, OLD, extra=strict).encode(), (root / CALLER).read_bytes()
        )


class LastChangeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.producer = Producer(self)
        self.first = self.producer.commit(callee="v1\n")
        self.unrelated = self.producer.commit(other="a\n")
        self.second = self.producer.commit(callee="v2\n")
        self.head = self.producer.commit(other="b\n")

    def ask(self, current: str) -> workflow_ref.Callee:
        return workflow_ref.last_change(parse(PILOT), current, None)

    def test_the_target_is_the_last_change_not_the_branch_head(self) -> None:
        self.assertNotEqual(self.head, self.second)
        for current in (self.first, self.unrelated):
            with self.subTest(current=current):
                self.assertEqual(
                    workflow_ref.Callee(self.second, False), self.ask(current)
                )

    def test_a_pin_that_holds_the_same_file_is_held(self) -> None:
        for name, current in (("at", self.second), ("after", self.head)):
            with self.subTest(name):
                self.assertEqual(
                    workflow_ref.Callee(self.second, True), self.ask(current)
                )

    def test_a_reverted_file_holds_at_the_older_commit(self) -> None:
        reverted = self.producer.commit(callee="v1\n")
        self.assertEqual(workflow_ref.Callee(reverted, True), self.ask(self.first))
        self.assertEqual(workflow_ref.Callee(reverted, False), self.ask(self.second))

    def test_a_merged_branch_counts_as_its_merge(self) -> None:
        work = self.producer.path
        git(work, "switch", "--quiet", "-c", "side")
        side = self.producer.commit(callee="v3\n")
        git(work, "switch", "--quiet", "main")
        self.producer.commit(other="c\n")
        git(work, "merge", "--quiet", "--no-ff", "-m", "merge", "side")
        merge = git(work, "rev-parse", "HEAD")
        self.producer.commit(other="d\n")
        found = self.ask(self.first)
        self.assertEqual(workflow_ref.Callee(merge, False), found)
        self.assertNotEqual(side, found.target)

    def test_a_pin_off_the_branch_blocks(self) -> None:
        work = self.producer.path
        git(work, "switch", "--quiet", "-c", "never-merged", self.first)
        stray = self.producer.commit(callee="v2\n")  # the same file as the target
        git(work, "switch", "--quiet", "main")
        for current in (stray, NEW):
            with self.subTest(current=current):
                with self.assertRaisesRegex(
                    workflow_ref.WorkflowRefError, "backward or off its branch"
                ):
                    self.ask(current)

    def test_a_missing_callee_blocks_by_name(self) -> None:
        self.producer.commit(callee=None)
        never = {
            **PILOT,
            "call": {"job": "pr", "workflow": ".github/workflows/never.yml"},
        }
        for binding in (PILOT, never):
            with self.subTest(binding=binding):
                with self.assertRaisesRegex(
                    workflow_ref.WorkflowRefError,
                    rf"{PRODUCER} main has no .github/workflows/.*nothing is proposed",
                ):
                    workflow_ref.last_change(parse(binding), self.first, None)

    def test_an_unreadable_producer_blocks(self) -> None:
        shutil.rmtree(self.producer.path)
        with self.assertRaisesRegex(workflow_ref.WorkflowRefError, "cannot read"):
            self.ask(self.first)


class ConvergeTests(unittest.TestCase):
    """The whole engine on a real consumer and producer, GitHub faked."""

    def setUp(self) -> None:
        self.producer = Producer(self)
        self.first = self.producer.commit(callee="v1\n")
        self.second = self.producer.commit(callee="v2\n")
        self.head = self.producer.commit(other="b\n")
        self.origin = self.producer.base / "origin.git"
        self.work = self.producer.base / "consumer"
        base = self.producer.base
        git(base, "init", "--quiet", "--bare", "--initial-branch=main", "origin.git")
        git(base, "init", "--quiet", "--initial-branch=main", "consumer")
        git(self.work, "remote", "add", "origin", str(self.origin))
        self.pull = mock.Mock(return_value={"number": 9})

    def start(self, revision: str) -> str:
        for name, text in (
            (CALLER, caller(revision, self.first)),
            (".l9/bindings.yaml", yaml.safe_dump(document(PILOT), sort_keys=False)),
        ):
            (self.work / name).parent.mkdir(parents=True, exist_ok=True)
            (self.work / name).write_text(text, encoding="utf-8")
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", "consumer")
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        return git(self.work, "rev-parse", "HEAD")

    def converge(self) -> converge.Verdict:
        bindings = model.load(self.work)
        assert bindings is not None and not bindings.rejected
        with (
            mock.patch.object(converge, "_pr", self.pull),
            mock.patch.object(converge, "_open_proposals", return_value=[]),
            mock.patch.object(
                converge, "_deliver_direct", side_effect=AssertionError("direct")
            ),
        ):
            [verdict] = converge.converge(
                bindings,
                self.work,
                "token",
                dry_run=False,
                # What the CLI passes: the organization delivers directly.
                delivery=defaults.delivery(),
            )
        return verdict

    def test_a_changed_callee_is_a_pull_request_never_a_direct_commit(self) -> None:
        self.assertEqual(converge.DIRECT, defaults.delivery()[model.WORKFLOW_REF])
        start = self.start(self.first)
        verdict = self.converge()
        self.assertEqual(converge.PROPOSED, verdict.state, verdict.detail)
        self.assertEqual((self.first, self.second), (verdict.current, verdict.target))
        self.assertEqual(start, git(self.origin, "rev-parse", "refs/heads/main"))
        branch = f"l9/binding/governance-pr/{self.second}"
        tip = git(self.origin, "rev-parse", f"refs/heads/{branch}")
        self.assertEqual(start, git(self.origin, "rev-parse", f"{tip}^"))
        self.assertEqual(CALLER, git(self.origin, "diff", "--name-only", start, tip))
        self.assertEqual(
            caller(self.second, self.first).strip(),
            git(self.origin, "show", f"{tip}:{CALLER}"),
        )
        message = git(self.origin, "log", "-1", "--format=%B", tip)
        self.assertNotIn(converge.SKIP_CI, message)
        body = self.pull.call_args.args[5]
        self.assertIn("(callee-last-change identity)", body)
        self.assertIn(f"Proof: `{CALLER}` must be green before merge", body)
        self.assertNotIn("with.", body)

    def test_an_unrelated_producer_merge_proposes_nothing(self) -> None:
        for name, pinned in (("the change", self.second), ("a later one", self.head)):
            with self.subTest(name):
                self.start(pinned)
                verdict = self.converge()
                self.assertEqual(converge.CONVERGED, verdict.state, verdict.detail)
                self.assertEqual(pinned, verdict.current)
                self.pull.assert_not_called()
        self.assertIn("where that file is the same", verdict.detail)
        self.assertEqual(
            "refs/heads/main",
            git(self.origin, "for-each-ref", "--format=%(refname)", "refs/heads"),
        )

    def test_a_missing_callee_is_blocked_not_moved(self) -> None:
        self.producer.commit(callee=None)
        start = self.start(self.first)
        verdict = self.converge()
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn(f"has no {CALLEE}", verdict.detail)
        self.assertEqual(start, git(self.origin, "rev-parse", "refs/heads/main"))
        self.pull.assert_not_called()

    def test_only_this_source_is_pull_only(self) -> None:
        self.assertTrue(converge._pull_only(parse(PILOT), CONSUMER))
        head = {**PILOT, "version_source": {"kind": "producer-head", "branch": "main"}}
        self.assertFalse(converge._pull_only(parse(head), CONSUMER))


class ProofTests(unittest.TestCase):
    """The unchanged merge gate, on the pilot's own shape."""

    HEAD = "a" * 40

    def settle(self, consumer: str, runs: list[dict]) -> tuple[bool, str, list[str]]:
        methods: list[str] = []

        def answer(method, url, token, payload=None):  # type: ignore[no-untyped-def]
            methods.append(method)
            if method == "PUT" and url.endswith("/pulls/9/merge"):
                return 200, {"merged": True}
            if url.endswith("/pulls/9"):
                return 200, {
                    "state": "open",
                    "draft": False,
                    "mergeable_state": "clean",
                    "head": {"sha": self.HEAD},
                    "base": {"ref": "main"},
                }
            if "/compare/" in url:
                return 200, {"behind_by": 0}
            if "/rules/branches/" in url:
                checks = {"required_status_checks": [{"context": "CI"}]}
                return 200, [{"type": "required_status_checks", "parameters": checks}]
            if "/actions/runs?head_sha=" in url:
                return 200, {"workflow_runs": runs}
            raise AssertionError(f"unexpected {method} {url}")

        with mock.patch.object(converge, "_request", side_effect=answer):
            merged, why = converge._settle(consumer, "t", 9, [parse(PILOT, consumer)])
        return merged, why, methods

    def run_of(self, status: str, conclusion: str | None) -> dict:
        return {
            "path": CALLER,
            "head_sha": self.HEAD,
            "status": status,
            "conclusion": conclusion,
            "created_at": "1",
        }

    def test_nothing_but_a_green_proof_merges(self) -> None:
        for name, runs in {
            "absent": [],
            "red": [self.run_of("completed", "failure")],
            # A caller GitHub could not load has a run, and no job started.
            "startup failure": [self.run_of("completed", "startup_failure")],
            "running": [self.run_of("in_progress", None)],
            "skipped": [self.run_of("completed", "skipped")],
        }.items():
            with self.subTest(name):
                merged, why, methods = self.settle(CONSUMER, runs)
                self.assertFalse(merged)
                self.assertIn(f"proof {CALLER} is not green", why)
                self.assertNotIn("PUT", methods)

    def test_green_merges_although_the_producer_is_held_as_a_consumer(self) -> None:
        self.assertIn(PRODUCER.lower(), model.HELD_REPOSITORIES)
        merged, why, methods = self.settle(
            CONSUMER, [self.run_of("completed", "success")]
        )
        self.assertTrue(merged, why)
        self.assertEqual(1, methods.count("PUT"))

    def test_the_producer_is_still_never_merged_into(self) -> None:
        merged, why, methods = self.settle(
            PRODUCER, [self.run_of("completed", "success")]
        )
        self.assertFalse(merged)
        self.assertIn(f"{PRODUCER} is held", why)
        self.assertEqual([], methods)


if __name__ == "__main__":
    unittest.main()

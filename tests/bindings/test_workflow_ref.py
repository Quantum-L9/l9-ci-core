"""The ``workflow-ref`` binding class (lane 8, META-TOPOLOGY-CONTINUOUS-DOGFOOD).

Founder ruling 2026-12-16: no more hand pinning. A workflow-ref binding moves a
non-Core reusable-workflow ``uses:`` pin and the same-revision input its job
passes. The first use is l9-meta-injector's ``release.yml`` job
``topology-acceptance`` (``accept-fed-packets.yml`` and ``topology_revision``),
so the fixture is shaped like it. What these tests hold:

* the declaration is closed, and the schema agrees with the loader;
* only an edge Core's ``.l9/binding-defaults.yaml`` admits may move;
* the call and its pair are located exactly, and every ambiguity blocks;
* both values move together byte-exactly, idempotently, never backward;
* converge proposes one commit and one pull request, a replay writes nothing,
  and a converged binding writes nothing.
"""

from __future__ import annotations

import contextlib
import io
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

from l9_bindings import converge, model, workflow_ref  # noqa: E402

CONSUMER = "Quantum-L9/l9-meta-injector"
RELEASE = ".github/workflows/release.yml"
TOPOLOGY = "Quantum-L9/l9-constellation-topology"
ACCEPT = ".github/workflows/accept-fed-packets.yml"
OLD = "4806492b203f8a701c6d32f1c16988b79636b0de"
NEW = "5" * 39 + "e"
PROOF = ".github/workflows/release.yml"

BINDING = {
    "id": "topology-acceptance",
    "producer": TOPOLOGY,
    "channel": "v0",
    "class": "workflow-ref",
    "file": RELEASE,
    "call": {
        "job": "topology-acceptance",
        "workflow": ACCEPT,
        "input": "topology_revision",
    },
    "version_source": {"kind": "producer-head", "branch": "main"},
}


def release(uses: str, paired: str, *, extra: str = "", job: str = "") -> str:
    """Meta's release.yml, reduced: the call, its pair and a sibling job."""
    return (
        "name: release\n"
        "on:\n  push:\n    branches: [main]\n"
        "jobs:\n"
        "  candidate:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: echo candidate\r\n"
        "  topology-acceptance:\n"
        "    needs: [candidate]\n"
        "    permissions:\n      contents: read\n"
        f"    uses: {TOPOLOGY}/{ACCEPT}@{uses}\n"
        "    with:\n"
        "      subjects: ${{ needs.candidate.outputs.subjects }}\n"
        "      # The same commit as the `uses:` ref. A test holds the two equal.\n"
        f"      topology_revision: {paired}\n"
        f"{extra}"
        "    secrets:\n"
        "      L9_GITHUB_READ_TOKEN: ${{ secrets.L9_GITHUB_READ_TOKEN }}\n"
        f"{job}"
        "  acceptance-verdict:\n"
        "    needs: [topology-acceptance]\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: echo verdict\n"
    )


def document(binding: dict) -> dict:
    return {"schema": "l9.bindings/v1", "consumer": CONSUMER, "bindings": [binding]}


def parse(binding: dict) -> model.Binding:
    return model.parse(document(binding)).bindings[0]


def run(cwd: pathlib.Path, *command: str) -> str:
    completed = subprocess.run(
        list(command), cwd=cwd, text=True, capture_output=True, check=False
    )
    if completed.returncode != 0:
        raise AssertionError(f"{command} failed: {completed.stderr}{completed.stdout}")
    return completed.stdout


def git(cwd: pathlib.Path, *arguments: str) -> str:
    return run(
        cwd,
        "git",
        "-c",
        "user.name=Workflow Ref Fixture",
        "-c",
        "user.email=workflow-ref@l9.invalid",
        "-c",
        "commit.gpgsign=false",
        *arguments,
    )


def workspace(test: unittest.TestCase, text: str) -> pathlib.Path:
    root = pathlib.Path(tempfile.mkdtemp(prefix="l9-workflow-ref-"))
    test.addCleanup(shutil.rmtree, root, True)
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / RELEASE).write_bytes(text.encode("utf-8"))
    return root


class ModelTests(unittest.TestCase):
    REFUSALS = {
        "core producer": {**BINDING, "producer": model.CORE_REPOSITORY},
        "no call": {k: v for k, v in BINDING.items() if k != "call"},
        "no file": {k: v for k, v in BINDING.items() if k != "file"},
        "not a workflow file": {**BINDING, "file": "release.yml"},
        "no source": {k: v for k, v in BINDING.items() if k != "version_source"},
        "core-qualified source": {
            **BINDING,
            "version_source": {"kind": "core-qualified"},
        },
        "no branch": {**BINDING, "version_source": {"kind": "producer-head"}},
        "bad branch": {
            **BINDING,
            "version_source": {"kind": "producer-head", "branch": "a..b"},
        },
        "unknown call key": {**BINDING, "call": {**BINDING["call"], "ref": "main"}},
        "fields": {**BINDING, "fields": {"version": "v", "revision": "r"}},
        "proof": {**BINDING, "policy": {"requires_proof": True}},
        "proof without requires_proof": {**BINDING, "proof": PROOF},
        "proof not a workflow": {
            **BINDING,
            "proof": "scripts/verify.ts",
            "policy": {"requires_proof": True},
        },
        "call on core-ref": {
            "id": "core",
            "producer": model.CORE_REPOSITORY,
            "channel": "v2",
            "class": "core-ref",
            "file": RELEASE,
            "version_source": {"kind": "core-qualified"},
            "call": BINDING["call"],
        },
        "producer-head on workflow-env": {
            "id": "pin",
            "producer": TOPOLOGY,
            "channel": "v0",
            "class": "workflow-env",
            "form": "commit",
            "env": [{"file": RELEASE, "key": "PIN"}],
            "version_source": {"kind": "producer-head", "branch": "main"},
        },
        "branch on readiness": {
            "id": "lib",
            "producer": TOPOLOGY,
            "channel": "v0",
            "class": "library",
            "lock": "uv.lock",
            "package": "p",
            "refresh": "uv lock --upgrade-package {package}",
            "version_source": {
                "kind": "deployed-readiness",
                "url": "https://example.invalid/readyz",
                "field": "version",
                "branch": "main",
            },
        },
    }

    def test_the_declaration_parses(self) -> None:
        binding = parse(BINDING)
        self.assertEqual(model.WORKFLOW_REF, binding.klass)
        self.assertEqual(
            model.Call("topology-acceptance", ACCEPT, "topology_revision"), binding.call
        )
        self.assertEqual("main", binding.version_source.branch)  # type: ignore[union-attr]

    def test_auto_merge_is_not_a_default_but_may_be_declared(self) -> None:
        self.assertFalse(parse(BINDING).policy.auto_merge)
        self.assertTrue(
            parse({**BINDING, "policy": {"auto_merge": True}}).policy.auto_merge
        )

    def test_each_refusal_is_refused(self) -> None:
        for name, binding in self.REFUSALS.items():
            with self.subTest(name), self.assertRaises(model.BindingsInvalid):
                parse(binding)


PROVEN = {
    **BINDING,
    "proof": PROOF,
    "policy": {"auto_merge": True, "requires_proof": True},
}


class ProofGateTests(unittest.TestCase):
    """auto_merge with requires_proof: merged only on a green proof at the live head.

    Meta's release.yml calls accept-fed-packets.yml at the proposed SHA, so
    its run on the proposal's head is the evidence the SHA was accepted. A run
    on another head (a stale one) is no evidence and is never read as such.
    """

    HEAD = "a" * 40

    def github(self, runs: list[dict]) -> mock.Mock:
        def answer(method, url, token, payload=None):  # type: ignore[no-untyped-def]
            path = url.split("api.github.com", 1)[-1]
            if method == "GET" and path.endswith("/pulls/9"):
                return 200, {
                    "state": "open",
                    "draft": False,
                    "mergeable_state": "clean",
                    "head": {"sha": self.HEAD},
                    "base": {"ref": "main"},
                }
            if method == "GET" and "/compare/" in path:
                return 200, {"behind_by": 0}
            if method == "GET" and "/rules/branches/" in path:
                checks = [{"context": "CI / smoke"}]
                parameters = {"required_status_checks": checks}
                return 200, [
                    {"type": "required_status_checks", "parameters": parameters}
                ]
            if method == "GET" and "/actions/runs?head_sha=" in path:
                sha = path.split("head_sha=", 1)[1].split("&", 1)[0]
                return 200, {
                    "workflow_runs": [run for run in runs if run["head_sha"] == sha]
                }
            if method == "PUT":
                return 200, {"merged": True}
            raise AssertionError(f"unexpected {method} {url}")

        return mock.Mock(side_effect=answer)

    def run_on(self, head: str, conclusion: str, path: str = PROOF) -> dict:
        return {
            "path": path,
            "head_sha": head,
            "status": "completed",
            "conclusion": conclusion,
            "created_at": "1",
        }

    def test_the_declaration_parses_and_both_keys_go_together(self) -> None:
        binding = parse(PROVEN)
        self.assertEqual(PROOF, binding.proof)
        self.assertTrue(binding.policy.requires_proof and binding.policy.auto_merge)
        with self.assertRaisesRegex(model.BindingsInvalid, "together"):
            parse({**BINDING, "proof": PROOF})

    def test_merge_waits_on_a_green_proof_at_the_live_head(self) -> None:
        cases = {
            "absent": ([], False),
            "stale head": ([self.run_on("b" * 40, "success")], False),
            "red": ([self.run_on(self.HEAD, "failure")], False),
            "another workflow": (
                [self.run_on(self.HEAD, "success", ".github/workflows/ci.yml")],
                False,
            ),
            "green on the live head": ([self.run_on(self.HEAD, "success")], True),
        }
        for name, (runs, expected) in cases.items():
            with self.subTest(name):
                github = self.github(runs)
                with mock.patch.object(converge, "_request", github):
                    merged, detail = converge._settle(CONSUMER, "t", 9, [parse(PROVEN)])
                self.assertIs(expected, merged, detail)
                puts = [c for c in github.call_args_list if c.args[0] == "PUT"]
                self.assertEqual(1 if expected else 0, len(puts))
                if not expected:
                    self.assertIn("proof .github/workflows/release.yml", detail)


class SchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import jsonschema

        schema = json.loads(
            (ROOT / ".l9" / "bindings.schema.json").read_text(encoding="utf-8")
        )
        validator_class = jsonschema.validators.validator_for(schema)
        validator_class.check_schema(schema)
        cls.validator = validator_class(schema)

    def valid(self, binding: dict) -> bool:
        return not list(self.validator.iter_errors(document(binding)))

    def test_the_declaration_passes(self) -> None:
        self.assertTrue(self.valid(BINDING))
        self.assertTrue(self.valid({**BINDING, "policy": {"auto_merge": True}}))
        self.assertTrue(self.valid(PROVEN))

    def test_what_the_loader_refuses_the_schema_refuses(self) -> None:
        for name, binding in ModelTests.REFUSALS.items():
            with self.subTest(name):
                self.assertFalse(self.valid(binding))


class AdmissionTests(unittest.TestCase):
    def test_cores_policy_admits_metas_topology_call(self) -> None:
        workflow_ref.admitted(CONSUMER, parse(BINDING))

    def test_an_unlisted_edge_is_refused_by_name(self) -> None:
        for consumer, binding in (
            ("Quantum-L9/l9-state", BINDING),
            (CONSUMER, {**BINDING, "call": {**BINDING["call"], "job": "other"}}),
            (CONSUMER, {**BINDING, "producer": "Quantum-L9/l9-state"}),
            (
                CONSUMER,
                {
                    **BINDING,
                    "call": {**BINDING["call"], "workflow": ".github/workflows/x.yml"},
                },
            ),
        ):
            with self.subTest(consumer=consumer, binding=binding):
                with self.assertRaisesRegex(
                    workflow_ref.WorkflowRefError, "not admitted"
                ):
                    workflow_ref.admitted(consumer, parse(binding))

    def test_a_malformed_policy_is_refused(self) -> None:
        policy = pathlib.Path(tempfile.mkdtemp()) / "policy.yaml"
        self.addCleanup(shutil.rmtree, policy.parent, True)
        policy.write_text("workflow_refs:\n  - consumer: x\n", encoding="utf-8")
        with self.assertRaisesRegex(workflow_ref.WorkflowRefError, "must be a list"):
            workflow_ref.admitted(CONSUMER, parse(BINDING), policy)


class LocateAndRewriteTests(unittest.TestCase):
    def test_the_pair_is_located(self) -> None:
        pin = workflow_ref.locate(workspace(self, release(OLD, OLD)), parse(BINDING))
        self.assertEqual(OLD, pin.revision)
        self.assertEqual(14, pin.line)

    def test_both_values_move_byte_exactly_and_idempotently(self) -> None:
        root = workspace(self, release(OLD, OLD))
        binding = parse(BINDING)
        self.assertEqual(2, workflow_ref.rewrite(root, binding, NEW))
        self.assertEqual(release(NEW, NEW).encode(), (root / RELEASE).read_bytes())
        self.assertEqual(0, workflow_ref.rewrite(root, binding, NEW))
        self.assertEqual(release(NEW, NEW).encode(), (root / RELEASE).read_bytes())

    def test_each_ambiguity_is_refused_and_nothing_is_written(self) -> None:
        cases = {
            "pair mismatch": (release(OLD, NEW), "pair must agree"),
            "floating ref": (release("main", OLD), "only a full 40-hex"),
            "short sha": (release(OLD[:12], OLD[:12]), "only a full 40-hex"),
            "input twice": (
                release(OLD, OLD, extra=f"      topology_revision: {OLD}\n"),
                "set twice",
            ),
            "another call": (
                release(
                    OLD, OLD, job=f"  again:\n    uses: {TOPOLOGY}/{ACCEPT}@{OLD}\n"
                ),
                "jobs.again also calls",
            ),
            "other producer": (
                release(OLD, OLD).replace(TOPOLOGY, "Quantum-L9/l9-state", 1),
                "not a call of",
            ),
            "no job": (
                release(OLD, OLD).replace("  topology-acceptance:", "  accept:"),
                "missing",
            ),
            "no input": (
                release(OLD, OLD).replace("topology_revision:", "revision:"),
                "missing",
            ),
        }
        for name, (text, reason) in cases.items():
            with self.subTest(name):
                root = workspace(self, text)
                with self.assertRaisesRegex(workflow_ref.WorkflowRefError, reason):
                    workflow_ref.rewrite(root, parse(BINDING), NEW)
                self.assertEqual(text.encode(), (root / RELEASE).read_bytes())

    def test_a_non_sha_target_is_refused(self) -> None:
        root = workspace(self, release(OLD, OLD))
        with self.assertRaisesRegex(workflow_ref.WorkflowRefError, "not a full"):
            workflow_ref.rewrite(root, parse(BINDING), "main")


class ObserveTests(unittest.TestCase):
    def answer(self, code: int, stdout: str) -> mock.Mock:
        return mock.Mock(
            return_value=subprocess.CompletedProcess([], code, stdout, "denied")
        )

    def test_the_branch_head_is_observed(self) -> None:
        with mock.patch.object(
            workflow_ref.remote, "_git", self.answer(0, f"{NEW}\trefs/heads/main\n")
        ) as call:
            self.assertEqual(NEW, workflow_ref.observe(parse(BINDING), "token"))
        self.assertIn("refs/heads/main", call.call_args.args[0])

    def test_an_unresolvable_producer_is_refused(self) -> None:
        for code, stdout in ((128, ""), (0, ""), (0, f"{NEW}\trefs/heads/mainline\n")):
            with self.subTest(code=code, stdout=stdout):
                with mock.patch.object(
                    workflow_ref.remote, "_git", self.answer(code, stdout)
                ):
                    with self.assertRaises(workflow_ref.WorkflowRefError):
                        workflow_ref.observe(parse(BINDING), None)


class ForwardTests(unittest.TestCase):
    def test_only_an_ancestor_moves(self) -> None:
        base = pathlib.Path(tempfile.mkdtemp(prefix="l9-workflow-ref-producer-"))
        self.addCleanup(shutil.rmtree, base, True)
        run(base, "git", "init", "--quiet", "--initial-branch=main", "producer")
        producer = base / "producer"
        shas = []
        for number in range(2):
            git(producer, "commit", "--quiet", "--allow-empty", "-m", str(number))
            shas.append(git(producer, "rev-parse", "HEAD").strip())
        url = mock.PropertyMock(return_value=f"file://{producer}")
        with mock.patch.object(model.Binding, "producer_url", url):
            workflow_ref.forward(parse(BINDING), shas[0], shas[1], None)
            with self.assertRaisesRegex(
                workflow_ref.WorkflowRefError, "never moves a pin backward"
            ):
                workflow_ref.forward(parse(BINDING), shas[1], shas[0], None)


class EvaluateTests(unittest.TestCase):
    def evaluate(self, text: str, consumer: str = CONSUMER) -> converge.Verdict:
        with (
            mock.patch.object(workflow_ref, "observe", return_value=NEW),
            mock.patch.object(workflow_ref, "forward") as forward,
        ):
            verdict = converge.evaluate(
                parse(BINDING), workspace(self, text), "token", consumer=consumer
            )
        self.forward = forward
        return verdict

    def test_drift_records_the_observed_head(self) -> None:
        verdict = self.evaluate(release(OLD, OLD))
        self.assertEqual(converge.DRIFTED, verdict.state)
        self.assertEqual((OLD, NEW), (verdict.current, verdict.target))
        self.assertIn(f"{TOPOLOGY} refs/heads/main observed at {NEW}", verdict.detail)
        assert verdict.identity is not None
        self.assertEqual(model.PRODUCER_HEAD, verdict.identity.source)
        self.forward.assert_called_once()

    def test_an_unchanged_head_is_converged(self) -> None:
        verdict = self.evaluate(release(NEW, NEW))
        self.assertEqual(converge.CONVERGED, verdict.state)
        self.forward.assert_not_called()

    def test_an_unadmitted_consumer_blocks(self) -> None:
        verdict = self.evaluate(release(OLD, OLD), consumer="Quantum-L9/l9-state")
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn("not admitted", verdict.detail)

    def test_a_split_pair_blocks(self) -> None:
        verdict = self.evaluate(release(OLD, NEW))
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn("pair must agree", verdict.detail)


class ConvergeTests(unittest.TestCase):
    BRANCH = f"l9/binding/topology-acceptance/{NEW}"

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="l9-workflow-ref-git-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.origin = self.base / "origin.git"
        self.work = self.base / "consumer"
        run(
            self.base,
            "git",
            "init",
            "--quiet",
            "--bare",
            "--initial-branch=main",
            str(self.origin),
        )
        run(
            self.base, "git", "init", "--quiet", "--initial-branch=main", str(self.work)
        )
        git(self.work, "remote", "add", "origin", str(self.origin))
        (self.work / ".l9").mkdir()
        (self.work / ".l9" / "bindings.yaml").write_text(
            yaml.safe_dump(document(BINDING), sort_keys=False), encoding="utf-8"
        )
        (self.work / ".github" / "workflows").mkdir(parents=True)

    def start(self, revision: str) -> str:
        (self.work / RELEASE).write_bytes(release(revision, revision).encode())
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", "consumer")
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        self.bindings = model.load(self.work)
        assert self.bindings is not None
        return git(self.work, "rev-parse", "HEAD").strip()

    def converge(self) -> tuple[list[converge.Verdict], mock.Mock, mock.Mock]:
        pull = mock.Mock(return_value={"number": 9})
        merge = mock.Mock(return_value=(False, "pending"))
        with (
            mock.patch.object(workflow_ref, "observe", return_value=NEW),
            mock.patch.object(workflow_ref, "forward"),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
            mock.patch.object(converge, "_open_proposals", return_value=[]),
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=False
            )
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

    def test_one_commit_moves_the_pair_and_nothing_else(self) -> None:
        start = self.start(OLD)
        verdicts, pull, merge = self.converge()
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        tip = self.origin_branch()
        assert tip is not None
        self.assertEqual(start, git(self.work, "rev-parse", f"{tip}^").strip())
        self.assertEqual(
            [RELEASE], git(self.work, "diff", "--name-only", start, tip).split()
        )
        shown = subprocess.run(
            ["git", "show", f"{tip}:{RELEASE}"],
            cwd=self.work,
            capture_output=True,
            check=True,
        ).stdout
        self.assertEqual(release(NEW, NEW).encode(), shown)
        body = pull.call_args.args[5]
        self.assertIn(f"`refs/heads/main` at `{NEW}` (producer-head identity)", body)
        self.assertIn("auto_merge=false", body)
        merge.assert_not_called()

    def test_a_replay_writes_nothing(self) -> None:
        self.start(OLD)
        self.converge()
        first = self.origin_branch()
        fresh = self.base / "rerun"
        run(self.base, "git", "clone", "--quiet", str(self.origin), str(fresh))
        self.work = fresh
        with mock.patch.object(converge, "_open_pull", return_value={"number": 9}):
            verdicts, pull, merge = self.converge()
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        self.assertIn("nothing written", verdicts[0].detail)
        self.assertEqual(first, self.origin_branch())
        pull.assert_not_called()
        merge.assert_not_called()

    def test_an_unchanged_head_writes_nothing(self) -> None:
        self.start(NEW)
        verdicts, pull, _ = self.converge()
        self.assertEqual([converge.CONVERGED], [v.state for v in verdicts])
        self.assertIsNone(self.origin_branch())
        pull.assert_not_called()


CONSUMER_SENTINEL = "consumer-write-sentinel-never-for-producers"
PRODUCER_SENTINEL = "producer-read-sentinel-contents-read-only"


class ProducerTokenTests(unittest.TestCase):
    """The producer is read with the producer read token, and only with it.

    binding-converge.yml mints the consumer token for the consumer alone, so a
    private producer (l9-constellation-topology) is unreadable with it. A
    second, contents:read token scoped to the admitted producers reaches the
    engine as ``L9_PRODUCER_READ_TOKEN``; it is the only credential offered to
    the producer's ls-remote and clone, and it is never printed.
    """

    def producer(self) -> tuple[str, list[str]]:
        base = pathlib.Path(tempfile.mkdtemp(prefix="l9-workflow-ref-public-"))
        self.addCleanup(shutil.rmtree, base, True)
        run(base, "git", "init", "--quiet", "--initial-branch=main", "producer")
        producer = base / "producer"
        shas = []
        for number in range(2):
            git(producer, "commit", "--quiet", "--allow-empty", "-m", str(number))
            shas.append(git(producer, "rev-parse", "HEAD").strip())
        return f"file://{producer}", shas

    def recorded(self) -> tuple[mock.Mock, mock.Mock]:
        observe = mock.Mock(return_value=NEW)
        forward = mock.Mock()
        return observe, forward

    def test_the_producer_token_reads_the_producer(self) -> None:
        observe, forward = self.recorded()
        with (
            mock.patch.object(workflow_ref, "observe", observe),
            mock.patch.object(workflow_ref, "forward", forward),
        ):
            verdict = converge.evaluate(
                parse(BINDING),
                workspace(self, release(OLD, OLD)),
                CONSUMER_SENTINEL,
                consumer=CONSUMER,
                producer_token=PRODUCER_SENTINEL,
            )
        self.assertEqual(converge.DRIFTED, verdict.state)
        self.assertEqual(PRODUCER_SENTINEL, observe.call_args.args[1])
        self.assertEqual(PRODUCER_SENTINEL, forward.call_args.args[3])

    def test_the_consumer_token_never_reaches_the_producer(self) -> None:
        calls: list[list[str]] = []
        tokens: list[str] = []

        def fake(arguments, token, cwd=None):
            calls.append(list(arguments))
            tokens.append(token)
            if arguments[0] == "ls-remote":
                return subprocess.CompletedProcess(
                    [], 0, f"{NEW}\trefs/heads/main\n", ""
                )
            return subprocess.CompletedProcess([], 0, "", "")

        for producer_token in (PRODUCER_SENTINEL, None):
            with self.subTest(producer_token=producer_token):
                calls.clear()
                tokens.clear()
                with mock.patch.object(workflow_ref.remote, "_git", fake):
                    verdict = converge.evaluate(
                        parse(BINDING),
                        workspace(self, release(OLD, OLD)),
                        CONSUMER_SENTINEL,
                        consumer=CONSUMER,
                        producer_token=producer_token,
                    )
                self.assertEqual(converge.DRIFTED, verdict.state)
                # ls-remote, clone, merge-base: every producer read.
                self.assertEqual(
                    ["ls-remote", "clone", "merge-base"], [c[0] for c in calls]
                )
                self.assertEqual([producer_token] * 3, tokens)
                self.assertNotIn(CONSUMER_SENTINEL, tokens)

    def test_the_token_is_in_no_argument_and_no_output(self) -> None:
        url, shas = self.producer()
        seen: list[subprocess.CompletedProcess] = []
        real = subprocess.run

        def spy(command, **kwargs):
            completed = real(command, **kwargs)
            seen.append(completed)
            self.assertNotIn(PRODUCER_SENTINEL, " ".join(command))
            return completed

        binding = parse(BINDING)
        with (
            mock.patch.object(
                model.Binding, "producer_url", mock.PropertyMock(return_value=url)
            ),
            mock.patch.object(workflow_ref.remote.subprocess, "run", spy),
        ):
            self.assertEqual(shas[1], workflow_ref.observe(binding, PRODUCER_SENTINEL))
            workflow_ref.forward(binding, shas[0], shas[1], PRODUCER_SENTINEL)
            with self.assertRaises(workflow_ref.WorkflowRefError) as refused:
                workflow_ref.forward(binding, shas[1], shas[0], PRODUCER_SENTINEL)
        self.assertNotIn(PRODUCER_SENTINEL, str(refused.exception))
        self.assertTrue(seen)
        for completed in seen:
            self.assertNotIn(PRODUCER_SENTINEL, completed.stdout or "")
            self.assertNotIn(PRODUCER_SENTINEL, completed.stderr or "")

    def test_the_cli_reads_the_variable_and_prints_no_token(self) -> None:
        root = workspace(self, release(OLD, OLD))
        (root / ".l9").mkdir()
        (root / ".l9" / "bindings.yaml").write_text(
            yaml.safe_dump(document(BINDING), sort_keys=False), encoding="utf-8"
        )
        observe, forward = self.recorded()
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(
                "os.environ", {converge.PRODUCER_TOKEN_VARIABLE: PRODUCER_SENTINEL}
            ),
            mock.patch.object(workflow_ref, "observe", observe),
            mock.patch.object(workflow_ref, "forward", forward),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = converge.main(
                [
                    "--workspace",
                    str(root),
                    "--token",
                    CONSUMER_SENTINEL,
                    "plan",
                    "--json",
                ]
            )
        self.assertEqual(3, code)
        self.assertEqual(PRODUCER_SENTINEL, observe.call_args.args[1])
        for text in (out.getvalue(), err.getvalue()):
            self.assertNotIn(PRODUCER_SENTINEL, text)
            self.assertNotIn(CONSUMER_SENTINEL, text)

    def test_no_token_still_reads_a_public_producer(self) -> None:
        url, shas = self.producer()
        root = workspace(self, release(shas[0], shas[0]))
        with mock.patch.object(
            model.Binding, "producer_url", mock.PropertyMock(return_value=url)
        ):
            verdict = converge.evaluate(
                parse(BINDING), root, CONSUMER_SENTINEL, consumer=CONSUMER
            )
        self.assertEqual(converge.DRIFTED, verdict.state, verdict.detail)
        self.assertEqual((shas[0], shas[1]), (verdict.current, verdict.target))


class ProducersTests(unittest.TestCase):
    """``producers`` is the whole scope of the producer read token."""

    def test_only_admitted_workflow_ref_producers_are_listed(self) -> None:
        library = {
            "id": "sdk",
            "producer": "Quantum-L9/Gate_SDK",
            "channel": "v1",
            "class": "library",
            "lock": "uv.lock",
            "package": "l9-ci-sdk",
            "refresh": "uv lock --upgrade-package {package}",
        }
        stranger = {
            **BINDING,
            "id": "elsewhere",
            "producer": "Quantum-L9/l9-state",
        }
        bindings = model.parse(
            {
                "schema": "l9.bindings/v1",
                "consumer": CONSUMER,
                "bindings": [BINDING, library, stranger],
            }
        )
        self.assertEqual([TOPOLOGY], workflow_ref.producers(bindings))

    def test_the_cli_prints_json_and_an_empty_list_without_bindings(self) -> None:
        root = workspace(self, release(OLD, OLD))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(
                0,
                converge.main(
                    ["--workspace", str(root), "--consumer", CONSUMER, "producers"]
                ),
            )
        self.assertEqual([], json.loads(out.getvalue()))
        (root / ".l9").mkdir()
        (root / ".l9" / "bindings.yaml").write_text(
            yaml.safe_dump(document(BINDING), sort_keys=False), encoding="utf-8"
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(0, converge.main(["--workspace", str(root), "producers"]))
        self.assertEqual([TOPOLOGY], json.loads(out.getvalue()))


if __name__ == "__main__":
    unittest.main()

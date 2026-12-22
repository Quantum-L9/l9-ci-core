"""core-self: the binding engine advances Core's own pins (AGENTS.md section 84).

Every test runs the engine on a real git repository shaped like Core: an
``org-ci.yml`` and a second workflow pinning a Core action and a Core reusable
workflow, the action, ``tools/``, ``docs/`` and ``tests/``. The renderers of
the generated workflows are small stand-ins, so the rewrite path runs end to
end without Core's fleet. Only the REST layer is stubbed.

What is proved, in the order the founder directive names it:

* **detect:** a runtime change since the pinned revision drifts; documentation,
  tests, an unreferenced workflow and the advance itself do not (no recursion);
  a partial earlier move drifts; a backward or incoherent pin blocks;
* **advance:** every hand-written self-pin moves to the candidate in one
  commit, the generated workflows are re-rendered, and nothing else changes;
* **qualify:** always a pull request whose proof is the promotion canary, even
  when the delivery policy says ``direct``; the model refuses a core-self
  binding without that proof, or in any repository but Core;
* **one candidate at a time:** an older engine proposal is closed, foreign and
  current ones are not; the settle path recognises a core-self proposal.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock as mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import converge, core_ref, model  # noqa: E402

CORE = model.CORE_REPOSITORY
ORG_CI = ".github/workflows/org-ci.yml"
OTHER = ".github/workflows/publish-analysis.yml"
REUSABLE = ".github/workflows/analyze-semgrep.yml"
UNREFERENCED = ".github/workflows/self-ci.yml"
#: Reusable but referenced by no self-pin, like release-runner.yml: the fleet
#: calls it at the qualified revision through a core-ref binding.
CALLED = ".github/workflows/release-runner.yml"
ACTION = ".github/actions/resolve-governance/action.yml"

DECLARATION = textwrap.dedent(
    """\
    schema: l9.bindings/v1
    consumer: Quantum-L9/l9-ci-core
    bindings:
      - id: core-self
        producer: Quantum-L9/l9-ci-core
        channel: v2
        class: core-self
        version_source:
          kind: core-candidate
        proof: .github/workflows/promotion-canary.yml
        policy:
          auto_merge: true
          requires_proof: true
    """
)

#: Stand-in renderers: each writes its generated workflow from org-ci.yml's
#: pins, so a test can see it ran on the rewritten tree. ``render --check``
#: verifies the canary the same way.
SINK_RENDERER = textwrap.dedent(
    """\
    import pathlib, sys
    root = pathlib.Path(__file__).resolve().parents[1]
    pins = [line for line in (root / ".github/workflows/org-ci.yml").read_text().splitlines() if "uses:" in line]
    (root / ".github/workflows/nightly-sink.yml").write_text("# generated\\n" + "\\n".join(pins) + "\\n")
    """
)
CANARY_RENDERER = textwrap.dedent(
    """\
    import pathlib, sys
    root = pathlib.Path(__file__).resolve().parents[1]
    pins = [line for line in (root / ".github/workflows/org-ci.yml").read_text().splitlines() if "uses:" in line]
    text = "# canary\\n" + "\\n".join(pins) + "\\n"
    target = root / ".github/workflows/promotion-canary.yml"
    if "--check" in sys.argv:
        sys.exit(0 if target.read_text() == text else 1)
    target.write_text(text)
    """
)


def git(cwd: pathlib.Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(f"git {arguments}: {result.stderr}")
    return result.stdout.strip()


def reusable(pin: str, extra: str = "") -> str:
    return (
        "on: workflow_call\n"
        "jobs:\n"
        "  scan:\n"
        "    steps:\n"
        f"      - uses: {CORE}/.github/actions/resolve-governance@{pin}\n" + extra
    )


def workflow(pin: str, extra: str = "") -> str:
    return (
        "jobs:\n"
        "  analyze:\n"
        "    steps:\n"
        f"      - uses: {CORE}/.github/actions/resolve-governance@{pin} # pinned\n"
        f"  scan:\n"
        f"    uses: {CORE}/.github/workflows/analyze-semgrep.yml@{pin}\n" + extra
    )


class Repository(unittest.TestCase):
    """A Core-shaped repository whose pins name a real ancestor."""

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-self-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.origin = self.base / "origin.git"
        self.work = self.base / "core"
        git(
            self.base,
            "init",
            "--quiet",
            "--bare",
            "--initial-branch=main",
            str(self.origin),
        )
        git(self.base, "init", "--quiet", "--initial-branch=main", str(self.work))
        git(self.work, "remote", "add", "origin", str(self.origin))
        self.write("README.md", "core\n")
        root = self.commit("root")
        self.write(ORG_CI, workflow(root))
        self.write(OTHER, workflow(root))
        self.write(REUSABLE, reusable(root))
        self.write(UNREFERENCED, "on: pull_request\njobs: {}\n")
        self.write(CALLED, "on:\n  workflow_call: {}\njobs: {}\n")
        self.write(ACTION, "runs: {using: composite, steps: []}\n")
        self.write("tools/engine.py", "VALUE = 1\n")
        self.write("tools/nightly_sink.py", SINK_RENDERER)
        self.write("tools/promotion_canary.py", CANARY_RENDERER)
        self.write("docs/guide.md", "guide\n")
        self.write("tests/test_x.py", "X = 1\n")
        self.write(".l9/bindings.yaml", DECLARATION)
        content = self.commit("content")
        # The advance of the content commit, as the engine would make it: only
        # the self-pins move. After it, Core is converged (no recursion).
        self.write(ORG_CI, workflow(content))
        self.write(OTHER, workflow(content))
        self.write(REUSABLE, reusable(content))
        self.render()
        self.pinned = content
        self.commit("advance")
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        bindings = model.load(self.work)
        assert bindings is not None
        self.bindings = bindings
        self.binding = bindings.by_id("core-self")

    def write(self, path: str, text: str) -> None:
        target = self.work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", message)
        return git(self.work, "rev-parse", "HEAD")

    def render(self) -> None:
        for tool, command in core_ref.SELF_RENDERERS:
            subprocess.run(
                [sys.executable, "-I", tool, command], cwd=self.work, check=True
            )

    def evaluate(self, consumer: str = CORE) -> converge.Verdict:
        return converge.evaluate(self.binding, self.work, None, consumer=consumer)


class DetectTests(Repository):
    def test_the_advance_itself_is_converged(self) -> None:
        verdict = self.evaluate()
        self.assertEqual(converge.CONVERGED, verdict.state, verdict.detail)
        self.assertEqual(self.pinned, verdict.target)

    def test_documentation_and_tests_are_not_runtime(self) -> None:
        self.write("docs/guide.md", "guide, revised\n")
        self.write("tests/test_x.py", "X = 2\n")
        self.write("NOTES.md", "notes\n")
        self.commit("docs and tests")
        self.assertEqual(converge.CONVERGED, self.evaluate().state)

    def test_an_unreferenced_workflow_is_not_runtime(self) -> None:
        self.write(UNREFERENCED, "on: pull_request\njobs: {changed: {}}\n")
        self.commit("self ci")
        self.assertEqual(converge.CONVERGED, self.evaluate().state)

    def test_an_unreferenced_reusable_workflow_change_drifts(self) -> None:
        """release-runner.yml case (#724): no Core self-pin references it, but
        a consumer's core-ref binding calls it at the qualified revision, so a
        change to it must move the qualified revision."""
        self.write(CALLED, "on:\n  workflow_call: {}\njobs: {run: {}}\n")
        head = self.commit("reusable, called by the fleet")
        verdict = self.evaluate()
        self.assertEqual(converge.DRIFTED, verdict.state, verdict.detail)
        self.assertEqual(head, verdict.target)
        self.assertIn(CALLED, verdict.detail)

    def test_a_workflow_that_stops_being_reusable_still_drifts(self) -> None:
        self.write(CALLED, "on: pull_request\njobs: {run: {}}\n")
        self.commit("no longer callable")
        verdict = self.evaluate()
        self.assertEqual(converge.DRIFTED, verdict.state, verdict.detail)
        self.assertIn(CALLED, verdict.detail)

    def test_tools_change_drifts_to_the_checkout(self) -> None:
        self.write("tools/engine.py", "VALUE = 2\n")
        head = self.commit("tools")
        verdict = self.evaluate()
        self.assertEqual(converge.DRIFTED, verdict.state, verdict.detail)
        self.assertEqual(head, verdict.target)
        self.assertEqual(self.pinned, verdict.current)
        self.assertIn("tools/engine.py", verdict.detail)

    def test_an_action_change_drifts(self) -> None:
        self.write(ACTION, "runs: {using: composite, steps: [{run: echo}]}\n")
        self.commit("action")
        verdict = self.evaluate()
        self.assertEqual(converge.DRIFTED, verdict.state)
        self.assertIn(ACTION, verdict.detail)

    def test_a_referenced_reusable_workflow_change_drifts(self) -> None:
        self.write(REUSABLE, reusable(self.pinned, "      - run: echo changed\n"))
        self.commit("reusable")
        verdict = self.evaluate()
        self.assertEqual(converge.DRIFTED, verdict.state)
        self.assertIn(REUSABLE, verdict.detail)

    def test_the_advance_moved_a_referenced_workflow_and_is_masked(self) -> None:
        # setUp's advance rewrote REUSABLE's pin, a runtime path: only its
        # self-pin SHA differs, so it is masked and nothing is changed.
        state = core_ref.self_candidate(self.work)
        self.assertEqual((), state.changed)
        self.assertNotEqual(
            git(self.work, "show", f"{self.pinned}:{REUSABLE}"),
            (self.work / REUSABLE).read_text().rstrip("\n"),
        )

    def test_a_partial_earlier_move_drifts(self) -> None:
        root = git(self.work, "rev-list", "--max-parents=0", "HEAD")
        self.write(OTHER, workflow(root))
        self.commit("partial")
        verdict = self.evaluate()
        self.assertEqual(converge.DRIFTED, verdict.state, verdict.detail)
        self.assertIn(OTHER, verdict.detail)

    def test_a_pin_that_is_not_an_ancestor_blocks(self) -> None:
        git(self.work, "switch", "--quiet", "-c", "side")
        self.write("tools/side.py", "S = 1\n")
        side = self.commit("side")
        git(self.work, "switch", "--quiet", "main")
        self.write(ORG_CI, workflow(side))
        self.write(OTHER, workflow(side))
        self.commit("pins a side commit")
        verdict = self.evaluate()
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn("not an ancestor", verdict.detail)

    def test_org_ci_at_two_revisions_blocks(self) -> None:
        root = git(self.work, "rev-list", "--max-parents=0", "HEAD")
        self.write(
            ORG_CI,
            workflow(self.pinned)
            + f"      - uses: {CORE}/.github/actions/resolve-governance@{root}\n",
        )
        self.commit("incoherent")
        verdict = self.evaluate()
        self.assertEqual(converge.BLOCKED, verdict.state)
        self.assertIn("only one coherent", verdict.detail)

    def test_any_other_consumer_is_refused(self) -> None:
        verdict = self.evaluate(consumer="Quantum-L9/Cognitive.Engine.Graphs")
        self.assertEqual(converge.BLOCKED, verdict.state)

    def test_generated_workflows_are_not_hand_written_pins(self) -> None:
        self.assertEqual(
            tuple(sorted((ORG_CI, OTHER, REUSABLE))),
            tuple(sorted(core_ref.self_files(self.work))),
        )


class ShallowCheckoutTests(Repository):
    """binding-converge.yml checks the consumer out at depth 1 (actions/checkout's
    default). Evaluated in such a checkout, core-self must reach the same
    verdict as in a complete one: the pins' ancestry check must not read a
    forward move as backward because HEAD's history is cut (CI-RECEIPT-INTEGRITY)."""

    def shallow(self) -> pathlib.Path:
        git(self.base, "--git-dir", str(self.origin), "config",
            "uploadpack.allowReachableSHA1InWant", "true")  # fmt: skip
        target = self.base / "shallow"
        # A file:// URL: a plain path clone ignores --depth.
        git(self.base, "clone", "--quiet", "--depth", "1",
            f"file://{self.origin}", str(target))  # fmt: skip
        self.assertEqual("true", git(target, "rev-parse", "--is-shallow-repository"))
        return target

    def test_the_advance_is_converged_in_a_depth_one_checkout(self) -> None:
        verdict = converge.evaluate(self.binding, self.shallow(), None, consumer=CORE)
        self.assertEqual(converge.CONVERGED, verdict.state, verdict.detail)
        self.assertEqual(self.pinned, verdict.target)

    def test_a_tools_change_drifts_in_a_depth_one_checkout(self) -> None:
        self.write("tools/engine.py", "VALUE = 2\n")
        head = self.commit("tools")
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        verdict = converge.evaluate(self.binding, self.shallow(), None, consumer=CORE)
        self.assertEqual(converge.DRIFTED, verdict.state, verdict.detail)
        self.assertEqual((self.pinned, head), (verdict.current, verdict.target))
        self.assertIn("tools/engine.py", verdict.detail)

    def test_a_checkout_that_stays_shallow_refuses_rather_than_guesses(self) -> None:
        """When the history cannot be completed, ancestry is unknown: the
        binding blocks with that reason, never "not an ancestor"."""

        target = self.shallow()
        real = core_ref._git

        def no_unshallow(arguments, cwd=None):  # type: ignore[no-untyped-def]
            if "--unshallow" in arguments:
                return ""  # the fetch "succeeds" but brings nothing
            return real(arguments, cwd)

        with mock.patch.object(core_ref, "_git", side_effect=no_unshallow):
            verdict = converge.evaluate(self.binding, target, None, consumer=CORE)
        self.assertEqual(converge.BLOCKED, verdict.state, verdict.detail)
        self.assertIn("still shallow", verdict.detail)
        self.assertNotIn("not an ancestor", verdict.detail)

    def test_an_unanswerable_ancestry_check_is_unknown_not_backward(self) -> None:
        real = core_ref.remote._git

        def broken_merge_base(arguments, *rest, **options):  # type: ignore[no-untyped-def]
            if arguments[:2] == ["merge-base", "--is-ancestor"]:
                return subprocess.CompletedProcess(
                    arguments, 128, "", "fatal: bad object"
                )
            return real(arguments, *rest, **options)

        with mock.patch.object(core_ref.remote, "_git", side_effect=broken_merge_base):
            verdict = converge.evaluate(self.binding, self.work, None, consumer=CORE)
        self.assertEqual(converge.BLOCKED, verdict.state, verdict.detail)
        self.assertIn("is unknown", verdict.detail)
        self.assertNotIn("not an ancestor", verdict.detail)


class AdvanceTests(Repository):
    def drift(self) -> str:
        self.write("tools/engine.py", "VALUE = 2\n")
        head = self.commit("tools")
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        return head

    def run_converge(self, delivery: dict[str, str] | None) -> tuple:
        pull = mock.Mock(return_value={"number": 900})
        settle = mock.Mock(return_value=(False, "promotion canary not green"))
        close = mock.Mock(return_value=[])
        direct = mock.Mock(side_effect=AssertionError("core-self went direct"))
        with (
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", settle),
            mock.patch.object(converge, "_close_superseded", close),
            mock.patch.object(converge, "_deliver_direct", direct),
            mock.patch.object(converge, "_open_pull", return_value=None),
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=False, delivery=delivery
            )
        return verdicts, pull, close

    def test_one_pull_request_moves_every_pin_even_under_direct_policy(self) -> None:
        head = self.drift()
        delivery = {klass: converge.DIRECT for klass in model.CLASSES}
        verdicts, pull, close = self.run_converge(delivery)
        (verdict,) = verdicts
        self.assertEqual(converge.PROPOSED, verdict.state, verdict.detail)
        pull.assert_called_once()
        branch = pull.call_args.args[2]
        self.assertEqual(f"l9/binding/core-self/{head}", branch)
        close.assert_called_once()
        self.assertIn(model.CORE_SELF_PROOF, pull.call_args.args[5])
        tip = git(self.work, "rev-parse", f"refs/remotes/origin/{branch}")
        self.assertEqual(head, git(self.work, "rev-parse", f"{tip}^"))
        changed = set(git(self.work, "diff", "--name-only", head, tip).splitlines())
        self.assertEqual(
            {ORG_CI, OTHER, REUSABLE, *core_ref.SELF_GENERATED},
            changed,
        )
        for path in (ORG_CI, OTHER, REUSABLE, ".github/workflows/promotion-canary.yml"):
            text = git(self.work, "show", f"{tip}:{path}")
            self.assertNotIn(self.pinned, text, path)
            self.assertIn(head, text, path)

    def test_after_the_advance_merges_core_is_converged(self) -> None:
        self.drift()
        _, pull, _ = self.run_converge(None)
        branch = pull.call_args.args[2]
        tip = git(self.work, "rev-parse", f"refs/remotes/origin/{branch}")
        git(self.work, "switch", "--quiet", "--discard-changes", "main")
        git(self.work, "merge", "--quiet", "--ff-only", tip)
        self.assertEqual(converge.CONVERGED, self.evaluate().state)


class ModelTests(unittest.TestCase):
    def parse(self, consumer: str = CORE, **changes: object) -> model.Bindings:
        import yaml

        document = yaml.safe_load(DECLARATION)
        document["consumer"] = consumer
        document["bindings"][0].update(changes)
        return model.parse(document)

    def test_core_declares_it(self) -> None:
        (binding,) = self.parse().bindings
        self.assertEqual(model.CORE_SELF, binding.klass)
        self.assertTrue(binding.policy.auto_merge)
        self.assertTrue(binding.policy.requires_proof)

    def test_no_other_repository_may_declare_it(self) -> None:
        with self.assertRaises(model.BindingsInvalid):
            self.parse(consumer="Quantum-L9/Cognitive.Engine.Graphs")

    def test_the_canary_proof_is_required(self) -> None:
        with self.assertRaises(model.BindingsInvalid):
            self.parse(proof=".github/workflows/self-ci.yml")
        with self.assertRaises(model.BindingsInvalid):
            self.parse(policy={"requires_proof": False})

    def test_it_names_no_file(self) -> None:
        with self.assertRaises(model.BindingsInvalid):
            self.parse(file=ORG_CI)

    def test_core_candidate_is_its_source_only(self) -> None:
        with self.assertRaises(model.BindingsInvalid):
            model.parse(
                {
                    "schema": model.SCHEMA,
                    "consumer": "Quantum-L9/Constellation.Gate",
                    "bindings": [
                        {
                            "id": "core-release",
                            "producer": CORE,
                            "channel": "v2",
                            "class": model.CORE_REF,
                            "file": ".github/workflows/l9-release.yml",
                            "version_source": {"kind": model.CORE_CANDIDATE},
                        }
                    ],
                }
            )

    def test_the_delivery_policy_cannot_name_it(self) -> None:
        from l9_bindings import defaults

        self.assertNotIn(model.CORE_SELF, defaults.DELIVERY_CLASSES)

    def test_core_declares_it_in_its_own_bindings(self) -> None:
        bindings = model.load(ROOT)
        assert bindings is not None
        self.assertEqual(model.CORE_SELF, bindings.by_id("core-self").klass)


class SupersedeTests(unittest.TestCase):
    def pull(self, number: int, ref: str, user: str = "Bot") -> dict:
        return {
            "number": number,
            "head": {"ref": ref, "repo": {"full_name": CORE}},
            "base": {"ref": "main"},
            "user": {"type": user},
        }

    def test_only_older_engine_proposals_are_closed(self) -> None:
        (binding,) = ModelTests().parse().bindings
        keep = "l9/binding/core-self/" + "b" * 40
        listing = [
            self.pull(1, "l9/binding/core-self/" + "a" * 40),
            self.pull(2, keep),
            self.pull(3, "l9/binding/core-self/" + "c" * 40, user="User"),
            self.pull(4, "l9/binding/shadow-harness/" + "d" * 40),
        ]
        calls: list[tuple[str, str]] = []

        def request(method: str, url: str, token: str, body=None):
            calls.append((method, url))
            return 200, listing if method == "GET" else {}

        with mock.patch.object(converge, "_request", side_effect=request):
            closed = converge._close_superseded(CORE, "token", binding, keep)
        self.assertEqual([1], closed)
        self.assertEqual(
            [("PATCH", f"{converge.API}/repos/{CORE}/pulls/1")],
            [call for call in calls if call[0] == "PATCH"],
        )

    def test_settle_recognises_a_core_self_proposal(self) -> None:
        bindings = ModelTests().parse()
        pull = self.pull(5, "l9/binding/core-self/" + "e" * 40)
        members, why = converge._proposal_members(bindings, pull, [ORG_CI])
        self.assertIsNone(why)
        self.assertEqual(["core-self"], [m.id for m in members])


if __name__ == "__main__":
    unittest.main()

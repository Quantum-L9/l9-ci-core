"""Core's own nightly shadow pins under the binding engine (MC-A487 item 1).

Core declares three workflow-env bindings in its own ``.l9/bindings.yaml``:
``shadow-assurance`` (l9-assurance) and ``shadow-harness`` (l9-harness), each
naming the shadow job env of nightly-full-suite.yml and of the rendered
nightly-sink.yml, and ``shadow-sdk`` (l9-ci-sdk), which only
nightly-full-suite.yml holds. It also declares two workflow-ref bindings,
``resolver-feedback`` and ``resolver-feedback-harvest`` (CI-MESH and the
pull-request failure harvest, tests/bindings/test_workflow_ref_resolver.py);
they are carried through the converge run below and must stay converged there.
What these tests hold, against Core's committed files:

* the engine plans each binding ``converged`` at today's pin;
* when a producer tag advances, one proposal moves that pin in both workflows
  in one commit, and nothing else;
* after the move, ``tools/nightly_sink.py render`` reproduces the moved
  nightly-sink.yml byte for byte: the generator reads the pins from
  nightly-full-suite.yml, so no literal is left that the engine does not move.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import nightly_sink  # noqa: E402
from l9_bindings import converge, model, remote, workflow_env, workflow_ref  # noqa: E402

CORE = "Quantum-L9/l9-ci-core"
FULL = ".github/workflows/nightly-full-suite.yml"
SINK = ".github/workflows/nightly-sink.yml"
ASSURANCE = "58d78b658f348e5d4b0850e499a822efdd87da62"  # l9-assurance v2.2.0
HARNESS = "2849072d14ab772d9cdf7f02a2360d537994f6ed"  # l9-harness v2.0.4
SDK = nightly_sink.read_shadow_sdk(ROOT)  # an l9-ci-sdk v2 release
ADVANCED = "a" * 39 + "b"  # l9-assurance v2.3.0, a release after today's

RELEASES = {
    "Quantum-L9/l9-assurance": {
        "v2.2.0": (2, 2, 0),
        ASSURANCE: (2, 2, 0),
        "v2.3.0": (2, 3, 0),
        ADVANCED: (2, 3, 0),
    },
    "Quantum-L9/l9-harness": {"v2.0.4": (2, 0, 4), HARNESS: (2, 0, 4)},
    "Quantum-L9/l9-ci-sdk": {"v2.9.9": (2, 9, 9), SDK: (2, 9, 9)},
}


def heads(assurance: tuple[str, str]) -> dict[str, remote.ChannelHead]:
    version, commit = assurance
    return {
        "Quantum-L9/l9-assurance": remote.ChannelHead(
            "v2", f"v{version}", version, commit, None
        ),
        "Quantum-L9/l9-harness": remote.ChannelHead(
            "v2", "v2.0.4", "2.0.4", HARNESS, None
        ),
        # Whatever release the pin names today stands as the newest one, so an
        # engine move of the SDK pin needs no edit here.
        "Quantum-L9/l9-ci-sdk": remote.ChannelHead("v2", "v2.9.9", "2.9.9", SDK, None),
    }


def identity(
    producer: str, head: remote.ChannelHead, token: str | None = None
) -> remote.ReleaseIdentity:
    return remote.ReleaseIdentity(
        repository=producer,
        channel=head.channel,
        tag=head.tag,
        version=head.version,
        commit=head.commit,
        files={},
        source="tag-only",
        release_url=None,
    )


def patched(assurance: tuple[str, str]) -> mock._patch:  # type: ignore[type-arg]
    """The producers' channels as ls-remote and the release API answer them."""
    table = heads(assurance)
    return mock.patch.multiple(
        converge,
        channel_head=mock.Mock(side_effect=lambda producer, *_: table[producer]),
        fetch_identity=mock.Mock(side_effect=identity),
    )


def releases(producer: str, channel: str, token: str | None) -> dict:
    return RELEASES[producer]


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
        "user.name=Core Nightly Fixture",
        "-c",
        "user.email=core-nightly@l9.invalid",
        "-c",
        "commit.gpgsign=false",
        *arguments,
    )


CORE_CALLER = ".github/workflows/core-nightly-feedback.yml"
HARVEST_CALLER = ".github/workflows/pr-failure-harvest.yml"
SELF_CALLER = ".github/workflows/self-nightly.yml"


def shadow(bindings: model.Bindings) -> list[model.Binding]:
    """Core's workflow-env bindings: the three nightly shadow pins."""
    return [b for b in bindings.bindings if b.klass == model.WORKFLOW_ENV]


class DeclarationTests(unittest.TestCase):
    def test_core_declares_one_binding_per_producer_auto_merged(self) -> None:
        bindings = model.load(ROOT)
        assert bindings is not None
        self.assertEqual(CORE, bindings.consumer)
        self.assertEqual(
            [
                "shadow-assurance",
                "shadow-harness",
                "shadow-sdk",
                "resolver-feedback",
                "resolver-feedback-harvest",
                "resolver-feedback-self",
                "core-self",
            ],
            [binding.id for binding in bindings.bindings],
        )
        for binding, key in zip(
            shadow(bindings),
            ("L9_ASSURANCE_RELEASE", "L9_HARNESS_PIN", "L9_SHADOW_SDK_REVISION"),
            strict=True,
        ):
            # The sink's shadow job projects nothing, so it has no SDK pin.
            files = (FULL,) if binding.id == "shadow-sdk" else (FULL, SINK)
            with self.subTest(binding.id):
                self.assertEqual(model.WORKFLOW_ENV, binding.klass)
                self.assertEqual(model.FORM_COMMIT, binding.form)
                # MC-A545: workflow-env takes the auto-merge default.
                self.assertTrue(binding.policy.auto_merge)
                self.assertEqual(
                    {(file, key, "shadow") for file in files},
                    {(t.file, t.key, t.job) for t in binding.env},
                )

    def test_the_generator_holds_no_pin_literal(self) -> None:
        text = (ROOT / "tools" / "nightly_sink.py").read_text(encoding="utf-8")
        for pin in (ASSURANCE, HARNESS, SDK):
            self.assertNotIn(pin, text)
        self.assertEqual((*nightly_sink.read_shadow_pins(), SDK), shadow_values(ROOT))


def shadow_values(root: pathlib.Path) -> tuple[str, ...]:
    bindings = model.load(ROOT)
    assert bindings is not None
    return tuple(
        workflow_env.occurrences(root, binding)[0].value for binding in shadow(bindings)
    )


class TodayTests(unittest.TestCase):
    def test_every_shadow_binding_plans_converged_at_todays_pins(self) -> None:
        bindings = model.load(ROOT)
        assert bindings is not None
        with (
            patched(("2.2.0", ASSURANCE)),
            mock.patch.object(workflow_env, "releases", side_effect=releases),
        ):
            verdicts = [
                converge.evaluate(binding, ROOT, None, consumer=CORE)
                for binding in shadow(bindings)
            ]
        self.assertEqual([converge.CONVERGED] * 3, [v.state for v in verdicts])
        self.assertEqual([ASSURANCE, HARNESS, SDK], [v.current for v in verdicts])


class AdvanceTests(unittest.TestCase):
    """A Core stand-in with a bare origin, holding Core's committed workflows."""

    BRANCH = "l9/binding/shadow-assurance/2.3.0"

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="l9-core-nightly-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.origin = self.base / "origin.git"
        self.work = self.base / "core"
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
        for path in (
            ".l9/bindings.yaml",
            FULL,
            SINK,
            CORE_CALLER,
            HARVEST_CALLER,
            SELF_CALLER,
        ):
            (self.work / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, self.work / path)
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", "core")
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        self.start = git(self.work, "rev-parse", "HEAD").strip()
        bindings = model.load(self.work)
        assert bindings is not None
        self.bindings = bindings

    def test_an_advanced_tag_is_one_atomic_proposal_the_generator_agrees_with(
        self,
    ) -> None:
        pull = mock.Mock(return_value={"number": 700, "node_id": "PR_NODE"})
        merge = mock.Mock(return_value=(False, "required check(s) not green"))

        # The three resolver edges ride along, each at its own seed: resolver main
        # is unchanged for each, so all stay converged and add nothing to the
        # shadow proposal.
        def seed(binding: model.Binding, token: str | None) -> str:
            del token
            return workflow_ref.locate(self.work, binding).revision

        with (
            patched(("2.3.0", ADVANCED)),
            mock.patch.object(workflow_env, "releases", side_effect=releases),
            mock.patch.object(workflow_ref, "observe", side_effect=seed),
            mock.patch.object(converge, "_pr", pull),
            mock.patch.object(converge, "_settle", merge),
            mock.patch.object(converge, "_open_proposals", return_value=[]),
        ):
            verdicts = converge.converge(
                self.bindings, self.work, "token", dry_run=False
            )
        # The fixture carries no org-ci.yml, so Core's core-self binding has no
        # self-pin to read and blocks without writing (tests/bindings/
        # test_core_self.py covers it on a real Core tree).
        self.assertEqual(
            [
                converge.PROPOSED,
                converge.CONVERGED,
                converge.CONVERGED,
                converge.CONVERGED,
                converge.CONVERGED,
                converge.CONVERGED,
                converge.BLOCKED,
            ],
            [v.state for v in verdicts],
        )
        pull.assert_called_once()
        self.assertEqual(self.BRANCH, pull.call_args.args[2])
        merge.assert_not_called()
        tip = git(self.work, "rev-parse", f"refs/remotes/origin/{self.BRANCH}").strip()
        self.assertEqual(self.start, git(self.work, "rev-parse", f"{tip}^").strip())
        self.assertEqual(
            sorted([FULL, SINK]),
            sorted(git(self.work, "diff", "--name-only", self.start, tip).split()),
        )
        moved = {path: git(self.work, "show", f"{tip}:{path}") for path in (FULL, SINK)}
        for path, text in moved.items():
            with self.subTest(path):
                original = (ROOT / path).read_text(encoding="utf-8")
                self.assertEqual(original.replace(ASSURANCE, ADVANCED), text)
        # The generator, reading the moved nightly-full-suite.yml, renders
        # exactly the moved nightly-sink.yml: `render --check` stays green.
        pins = nightly_sink.shadow_pins(moved[FULL])
        self.assertEqual((ADVANCED, HARNESS), pins)
        scan = (ROOT / nightly_sink.SCAN).read_text(encoding="utf-8")
        org_ci = (ROOT / nightly_sink.ORG_CI).read_text(encoding="utf-8")
        self.assertEqual(moved[SINK], nightly_sink.render_workflow(scan, org_ci, pins))


KEYS = nightly_sink.SHADOW_PIN_KEYS


class ShadowPinsTests(unittest.TestCase):
    """The generator's reader fails closed rather than defaulting a pin."""

    JOB = (
        "jobs:\n  shadow:\n    env:\n"
        f"      L9_ASSURANCE_RELEASE: {ASSURANCE}\n"
        f"      L9_HARNESS_PIN: {HARNESS}\n"
        "    steps: []\n"
    )

    def test_the_shadow_job_pins_are_read(self) -> None:
        self.assertEqual((ASSURANCE, HARNESS), nightly_sink.shadow_pins(self.JOB))

    def test_a_missing_short_or_doubled_pin_is_an_error(self) -> None:
        for name, text in {
            "missing": self.JOB.replace(f"      L9_HARNESS_PIN: {HARNESS}\n", ""),
            "short": self.JOB.replace(HARNESS, HARNESS[:12]),
            "no SDK pin": self.JOB,
            "doubled": self.JOB.replace(
                "    steps", f"      L9_HARNESS_PIN: {HARNESS}\n    steps"
            ),
            "another job": self.JOB.replace("  shadow:", "  other:"),
        }.items():
            key = (nightly_sink.SHADOW_SDK_KEY,) if name == "no SDK pin" else KEYS
            with self.subTest(name), self.assertRaises(nightly_sink.SinkError):
                nightly_sink._shadow_job_pins(text, key)


if __name__ == "__main__":
    unittest.main()

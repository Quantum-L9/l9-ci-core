"""MC-A558: a binding proposal merges when its CI completes, inside the run.

No CI-completion event reaches the engine's App identity without a new
credential, so the converge run that opened (or found) an auto-merge proposal
waits for it, bounded by ``--settle-wait``, asking the settle entry point
(``converge.settle``, the MC-A545/A557 gate) until GitHub reports it clean.
These tests hold: green within the wait merges; still pending at the deadline
is left open with the reason logged; red never merges; held repositories and
opted-out proposals are never waited on; a zero wait keeps the old behaviour.
"""

from __future__ import annotations

import http.client
import io
import itertools
import json
import pathlib
import sys
import unittest
import unittest.mock as mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))
if str(ROOT / "tests" / "bindings") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests" / "bindings"))

from l9_bindings import converge, model, remote  # noqa: E402
from test_auto_merge import CORE_REF, HEAD, LIBRARY, verdict  # noqa: E402
from test_settle import Proposal  # noqa: E402

LOCK_BRANCH = "l9/binding/sdk/1.2.3"


class Timeline(Proposal):
    """A proposal whose merge state moves on each read of the pull request."""

    def __init__(self, states: list[str | None], **shape: object) -> None:
        super().__init__(branch=LOCK_BRANCH, **shape)  # type: ignore[arg-type]
        self.states = list(states)

    def __call__(
        self, method: str, url: str, token: str, payload: dict | None = None
    ) -> tuple[int, object]:
        if method == "GET" and url.endswith("/pulls/7"):
            self.mergeable = (
                self.states.pop(0) if len(self.states) > 1 else self.states[0]
            )
        return super().__call__(method, url, token, payload)


class Clock:
    """A fake monotonic clock that only moves when the wait sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def run(
    github: Proposal,
    *bindings: dict,
    wait: float,
    consumer: str = "Quantum-L9/Constellation.Gate",
) -> tuple[list[converge.Verdict], Clock]:
    clock = Clock()

    def drifted(binding: model.Binding, *_: object, **__: object) -> converge.Verdict:
        return verdict(binding, converge.DRIFTED, HEAD)

    parsed = model.parse(
        {"schema": model.SCHEMA, "consumer": consumer, "bindings": list(bindings)}
    )
    with (
        mock.patch.object(converge, "evaluate", side_effect=drifted),
        mock.patch.object(converge, "_live_main_converged", return_value=None),
        mock.patch.object(converge, "_remote_branch", return_value="e" * 40),
        mock.patch.object(converge, "_open_pull", return_value={"number": 7}),
        mock.patch.object(converge, "_request", github),
        mock.patch.object(converge, "_clock", clock.time),
        mock.patch.object(converge, "_sleep", clock.sleep),
    ):
        verdicts = converge.converge(
            parsed, pathlib.Path("."), "token", dry_run=False, settle_wait=wait
        )
    return verdicts, clock


def merges(github: Proposal) -> list[str]:
    return [url for url, _ in github.writes() if url.endswith("/merge")]


class SettleWaitTests(unittest.TestCase):
    def test_green_within_the_wait_is_merged(self) -> None:
        # Pending (blocked) on the run's first look and through the first poll
        # (settle reads the pull request twice: its shape, then the gate),
        # then clean: the same run merges it at its live head after one sleep.
        github = Timeline(["blocked", "blocked", "blocked", "clean"])
        verdicts, clock = run(github, LIBRARY, wait=600)
        self.assertEqual([converge.MERGED], [v.state for v in verdicts])
        self.assertIn(f"merged #7 at {HEAD[:12]}", verdicts[0].detail)
        self.assertEqual(1, len(merges(github)))
        self.assertEqual([converge.SETTLE_POLL_SECONDS], clock.sleeps)

    def test_a_lost_connection_is_asked_again(self) -> None:
        # One dropped read used to end the run with a traceback, and the
        # proposal waited for the next day's.
        github = Timeline(["blocked", "clean"])
        reads = itertools.count(1)

        def urlopen(request, timeout=None):  # noqa: ANN001 - transport signature
            # Request 1 is the run's first look. The next reads open the wait's
            # two rounds, and each loses every one of its tries.
            lost = range(2, 2 + 2 * (1 + len(remote.PAUSES)))
            if request.full_url.endswith("/pulls/7") and next(reads) in lost:
                raise http.client.RemoteDisconnected("closed without response")
            sent = json.loads(request.data) if request.data else None
            status, body = github(request.method, request.full_url, "token", sent)
            answer = io.BytesIO(json.dumps(body).encode())
            answer.status = status  # type: ignore[attr-defined]
            return answer

        with mock.patch.object(converge.urllib.request, "urlopen", urlopen):
            verdicts, clock = run(converge._request, LIBRARY, wait=600)
        self.assertEqual([converge.MERGED], [v.state for v in verdicts])
        self.assertEqual([converge.SETTLE_POLL_SECONDS] * 2, clock.sleeps)
        self.assertEqual(1, len(merges(github)))

    def test_a_timeout_leaves_the_proposal_open_and_says_why(self) -> None:
        github = Timeline(["blocked"])
        verdicts, clock = run(github, LIBRARY, wait=100)
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        detail = verdicts[0].detail
        self.assertIn("#7 not merged after waiting 100s for its CI", detail)
        self.assertIn("is blocked, not clean", detail)
        self.assertIn("left for the next run", detail)
        self.assertEqual([], merges(github))
        # Bounded: never sleeps past the deadline.
        self.assertLessEqual(sum(clock.sleeps), 100)

    def test_red_never_merges(self) -> None:
        # A failing required check reads `blocked` until the head changes; a
        # dirty or unstable head is not clean either. None of them merges.
        for state in ("blocked", "unstable", "dirty"):
            with self.subTest(state):
                github = Timeline([state])
                verdicts, _ = run(github, LIBRARY, wait=90)
                self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
                self.assertEqual([], merges(github))

    def test_a_zero_wait_settles_once_and_never_sleeps(self) -> None:
        github = Timeline(["blocked", "clean"])
        verdicts, clock = run(github, LIBRARY, wait=0)
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        self.assertEqual([], clock.sleeps)
        self.assertEqual([], merges(github))

    def test_held_and_opted_out_proposals_are_never_waited_on(self) -> None:
        for name, binding, consumer in (
            ("held", LIBRARY, "Quantum-L9/.github"),
            (
                "opt-out",
                {**LIBRARY, "policy": {"auto_merge": False}},
                "Quantum-L9/Constellation.Gate",
            ),
        ):
            with self.subTest(name):
                github = Timeline(["clean"], source=consumer)
                verdicts, clock = run(github, binding, wait=600, consumer=consumer)
                self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
                self.assertEqual([], clock.sleeps)
                self.assertEqual([], merges(github))

    def test_a_grouped_core_ref_proposal_is_waited_on_as_one(self) -> None:
        scan = {
            **CORE_REF,
            "id": "core-release-scan",
            "file": ".github/workflows/scan.yml",
        }
        github = Timeline(
            ["blocked", "clean"],
            files=(str(CORE_REF["file"]), str(scan["file"])),
        )
        github.branch = f"l9/binding/core-ref/{HEAD}"
        verdicts, _ = run(github, CORE_REF, scan, wait=600)
        self.assertEqual([converge.MERGED] * 2, [v.state for v in verdicts])
        self.assertEqual(1, len(merges(github)))


class CommandTests(unittest.TestCase):
    def test_settle_wait_is_bounded(self) -> None:
        for value in ("-1", str(converge.MAX_SETTLE_WAIT + 1), "soon"):
            with self.subTest(value):
                with mock.patch.object(
                    converge.defaults,
                    "resolve",
                    return_value=model.parse(
                        {
                            "schema": model.SCHEMA,
                            "consumer": "Quantum-L9/Constellation.Gate",
                            "bindings": [LIBRARY],
                        }
                    ),
                ):
                    code = converge.main(
                        ["--token", "t", "converge", "--settle-wait", value]
                    )
                self.assertEqual(1, code)

    def test_settle_wait_reaches_converge(self) -> None:
        with (
            mock.patch.object(
                converge.defaults,
                "resolve",
                return_value=model.parse(
                    {
                        "schema": model.SCHEMA,
                        "consumer": "Quantum-L9/Constellation.Gate",
                        "bindings": [LIBRARY],
                    }
                ),
            ),
            mock.patch.object(converge, "converge", return_value=[]) as called,
        ):
            converge.main(["--token", "t", "converge", "--settle-wait", "1500"])
        self.assertEqual(1500.0, called.call_args.kwargs["settle_wait"])


if __name__ == "__main__":
    unittest.main()

"""The engine closes its own open proposals once nobody should or can merge them.

In a held repository a person merges, so a proposal can still be open when the
next one arrives or has been merged. Nobody merges the old one any more. In
Cursor-Governance, #2286 stayed open after #2295 was merged, and the publish check
then refused each branch that changed the same file.

GitHub is a stand-in that keeps the open pull requests. A closed one leaves the
list, as it does there. So is the answer to whose branch it is: that rule runs on
real branches in ``test_converge_git.ExistingProposalTests``.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import pathlib
import sys
import time
import unittest
import unittest.mock as mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))
if str(ROOT / "tests" / "bindings") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests" / "bindings"))

from l9_bindings import converge, model  # noqa: E402
from test_auto_merge import (  # noqa: E402
    CONSUMER,
    CORE_REF,
    HEAD,
    LIBRARY,
    OTHER,
    SCAN,
    GitHub,
    parse,
    verdict,
)

HELD = "Quantum-L9/.github"
START = "5" * 40  # the commit the run checked out
RUN_BEGINS = 1_796_193_660  # 2026-12-02T06:41:00Z
OLD = f"l9/binding/core/{OTHER}"
NEW = f"l9/binding/core/{HEAD}"


def pull(number: int, branch: str, user: str = "Bot", source: str = HELD) -> dict:
    return {
        "number": number,
        "created_at": "2026-12-01T06:41:00Z",
        "head": {"ref": branch, "sha": HEAD, "repo": {"full_name": source}},
        "base": {"ref": "main"},
        "user": {"type": user},
    }


class Hub(GitHub):
    """The open pull requests, whose they are, comments, and what gets closed."""

    def __init__(self, *pulls: dict, refuses: str | None = None) -> None:
        super().__init__()
        self.open = {entry["number"]: entry for entry in pulls}
        self.refuses = refuses
        self.done: list[tuple[str, int]] = []
        self.comments: list[str] = []

    def __call__(
        self, method: str, url: str, token: str, payload: dict | None = None
    ) -> tuple[int, object]:
        path = url.split("api.github.com", 1)[-1]
        if self.refuses and self.refuses in f"{method} {path}":
            raise converge.writer.ApplyError(f"{method} {url} failed: no answer")
        if "/pulls?state=open&base=main" in path:
            page = int(path.rpartition("page=")[2])
            return 200, list(self.open.values())[(page - 1) * 100 : page * 100]
        number = next((int(part) for part in path.split("/") if part.isdigit()), 0)
        if f"/pulls/{number}/files?" in path:
            return 200, [{"filename": f} for f in self.open[number]["files"]]
        if method == "GET" and path.endswith(f"/pulls/{number}"):
            answers = self.open.get(number, {}).get("mergeable")
            if answers or number != 7:  # the merge gate reads #7 from ``GitHub``
                return 200, {"mergeable": answers.pop(0) if answers else True}
        if method == "POST" and path.endswith(f"/issues/{number}/comments"):
            assert payload is not None
            self.done.append(("comment", number))
            self.comments.append(payload["body"])
            return 201, {}
        if method == "PATCH" and payload == {"state": "closed"}:
            self.done.append(("close", number))
            del self.open[number]
            return 200, {}
        return super().__call__(method, url, token, payload)

    def owned(self, _: pathlib.Path, branch: str, tip: str, start: str) -> str | None:
        assert (tip, start) == (HEAD, START), (tip, start)
        on_it = [p for p in self.open.values() if p["head"]["ref"] == branch]
        taken = any(p.get("somebody's") for p in on_it)
        return None if taken else converge._OWNED_STALE


class OutdatedProposalTests(unittest.TestCase):
    def run_engine(
        self,
        hub: Hub,
        *bindings: dict,
        state: str = converge.DRIFTED,
        consumer: str = HELD,
        dry_run: bool = False,
        version: str = HEAD,
        checked_out: mock.Mock | None = None,
    ) -> list[converge.Verdict]:
        clock = [RUN_BEGINS]
        gmtime = time.gmtime

        def evaluate(
            binding: model.Binding, *_: object, **__: object
        ) -> converge.Verdict:
            clock[0] = RUN_BEGINS + 3600  # the work of a run takes a while
            made = verdict(binding, state, HEAD)
            assert made.identity is not None
            identity = dataclasses.replace(made.identity, version=version)
            return dataclasses.replace(made, identity=identity)

        self.said = io.StringIO()
        self.waited = mock.Mock()
        start = checked_out or mock.Mock(return_value=converge._Start(START, ""))
        with (
            mock.patch.object(converge, "evaluate", side_effect=evaluate),
            mock.patch.object(converge, "_live_main_converged", return_value=None),
            mock.patch.object(converge, "_remote_branch", return_value="e" * 40),
            mock.patch.object(converge, "_open_pull", return_value={"number": 7}),
            mock.patch.object(converge, "_start", start),
            mock.patch.object(converge, "_engine_owned", hub.owned),
            mock.patch.object(converge.time, "gmtime", lambda: gmtime(clock[0])),
            mock.patch.object(converge, "_request", hub),
            mock.patch.object(converge, "_sleep", self.waited),
            contextlib.redirect_stderr(self.said),
        ):
            return converge.converge(
                parse(*(bindings or (CORE_REF,)), consumer=consumer),
                pathlib.Path("."),
                "token",
                dry_run=dry_run,
            )

    def test_the_older_one_is_closed_and_told_why(self) -> None:
        hub = Hub(pull(6, OLD), pull(7, NEW))
        [reached] = self.run_engine(hub)
        self.assertEqual(converge.PROPOSED, reached.state)
        self.assertEqual([("close", 6), ("comment", 6)], hub.done)
        self.assertIn(f"`core` targets `{HEAD}` now (#7 already", hub.comments[0])
        self.assertEqual(
            f"core: #6 is out of date, the target is {HEAD}; closed\n",
            self.said.getvalue(),
        )

    def test_so_is_one_that_main_overtook(self) -> None:
        hub = Hub(pull(6, OLD))
        [reached] = self.run_engine(hub, state=converge.CONVERGED)
        self.assertEqual(converge.CONVERGED, reached.state)
        self.assertEqual([("close", 6), ("comment", 6)], hub.done)

    def test_a_merged_one_closes_its_predecessor(self) -> None:
        hub = Hub(pull(6, OLD, source=CONSUMER), pull(7, NEW, source=CONSUMER))
        [reached] = self.run_engine(hub, consumer=CONSUMER)
        self.assertEqual(converge.MERGED, reached.state)
        self.assertEqual([("close", 6), ("comment", 6)], hub.done)

    def test_a_release_is_compared_by_its_version_not_its_commit(self) -> None:
        # The target's own proposal stays while ``main`` lacks it, and closes as
        # already there, never as out of date, once ``main`` has it.
        for state, left_open in (
            (converge.DRIFTED, [6]),
            (converge.CONVERGED, []),
            (converge.DELIVERED, []),
        ):
            with self.subTest(state):
                hub = Hub(
                    pull(5, "l9/binding/sdk/1.3.3"), pull(6, "l9/binding/sdk/1.3.4")
                )
                self.run_engine(hub, LIBRARY, state=state, version="1.3.4")
                self.assertEqual(left_open, list(hub.open))
                self.assertTrue(hub.comments[0].startswith("Out of date: "))
                for said in hub.comments[1:]:
                    self.assertTrue(said.startswith("Already on `main`: "), said)

    def test_one_that_main_already_carries_is_closed_and_told_where(self) -> None:
        # Another pull request put version X on main; this one, for X, stayed.
        hub = Hub(pull(6, "l9/binding/sdk/1.3.4", source=CONSUMER))
        [reached] = self.run_engine(
            hub,
            LIBRARY,
            state=converge.CONVERGED,
            version="1.3.4",
            consumer=CONSUMER,
        )
        self.assertEqual(converge.CONVERGED, reached.state)
        self.assertEqual([("close", 6), ("comment", 6)], hub.done)
        self.assertEqual(
            "Already on `main`: `sdk` is at `1.3.4` there, so nothing is left to "
            f"merge ({reached.detail}). This run read `main` at {START}.\n\n"
            "Closed by the binding engine. To keep this pull request, push a "
            "commit of your own to its branch, then reopen it.",
            hub.comments[0],
        )
        self.assertEqual(
            "sdk: #6 proposes the current target, which main already carries; closed\n",
            self.said.getvalue(),
        )
        self.waited.assert_not_called()

    def test_a_group_is_closed_only_once_main_carries_every_member(self) -> None:
        group = pull(6, f"l9/binding/core-ref/{HEAD}")
        both = [str(CORE_REF["file"]), SCAN]
        members = parse(
            CORE_REF, {**CORE_REF, "id": "scan", "file": SCAN}, consumer=HELD
        ).bindings
        for name, files, second, closes in (
            ("every member is there", both, converge.CONVERGED, True),
            ("one member is not", both, converge.BLOCKED, False),
            ("one was merged elsewhere", both, converge.MERGED, False),
            ("the one that is not is no member", both[:1], converge.BLOCKED, True),
            ("a file no member owns", [*both, "x"], converge.CONVERGED, False),
            ("no file is named", [], converge.CONVERGED, False),
        ):
            with self.subTest(name):
                hub = Hub(group | {"files": files})
                states = (converge.CONVERGED, second)
                with (
                    mock.patch.object(converge, "_request", hub),
                    mock.patch.object(converge, "_engine_owned", hub.owned),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    converge._close_outdated(
                        HELD,
                        "token",
                        [
                            verdict(b, state, HEAD)
                            for b, state in zip(members, states, strict=True)
                        ],
                        "2026-12-02T06:41:00Z",
                        pathlib.Path("."),
                        converge._Start(START, ""),
                    )
                self.assertEqual([] if closes else [6], list(hub.open))

    def test_one_that_conflicts_with_main_makes_way_for_a_new_one(self) -> None:
        # The engine never rebuilds an open proposal: this one would stay for good.
        # Its pin can be on main already, from somebody else's change.
        for state, reaches in {
            converge.DRIFTED: converge.PROPOSED,
            converge.CONVERGED: converge.CONVERGED,
        }.items():
            with self.subTest(state):
                hub = Hub(pull(7, NEW) | {"mergeable": [None, False]})
                [reached] = self.run_engine(hub, state=state)
                self.assertEqual(reaches, reached.state)
                self.assertEqual([("close", 7), ("comment", 7)], hub.done)
                self.assertTrue(
                    hub.comments[0].startswith("Conflicts with `main`. If `main` still")
                )
                self.assertEqual(
                    "core: #7 proposes the current target but conflicts with main; "
                    "closed\n",
                    self.said.getvalue(),
                )
                self.waited.assert_called_once_with(converge.SETTLE_POLL_SECONDS)

    def test_one_without_a_proven_conflict_stays_open(self) -> None:
        for answers in ([True], [None, True], [None, None]):
            with self.subTest(answers=answers):
                hub = Hub(pull(7, NEW) | {"mergeable": list(answers)})
                self.run_engine(hub)
                self.assertEqual([], hub.done)
                self.assertEqual("", self.said.getvalue())

    def test_a_group_closes_the_group_and_the_lone_proposal_before_it(self) -> None:
        hub = Hub(
            pull(5, OLD),
            pull(6, f"l9/binding/core-ref/{OTHER}"),
            pull(7, f"l9/binding/core-ref/{HEAD}"),
        )
        self.run_engine(hub, CORE_REF, {**CORE_REF, "id": "scan", "file": SCAN})
        self.assertEqual([7], list(hub.open))

    def test_anything_else_stays_open(self) -> None:
        cases = {
            "on main, a person's": pull(6, NEW, user="User"),
            "on main, a fork's": pull(6, NEW, source="somebody/.github"),
            "on main, with somebody's work": pull(6, NEW) | {"somebody's": True},
            "on main, opened after this run began": pull(6, NEW)
            | {"created_at": "2026-12-02T06:42:00Z"},
            "another binding's": pull(6, f"l9/binding/memory/{OTHER}"),
            "a person's": pull(6, OLD, user="User"),
            "a fork's": pull(6, OLD, source="somebody/.github"),
            "no binding branch": pull(6, "claude/work"),
            "with somebody's work": pull(6, OLD) | {"somebody's": True},
            "in conflict, with somebody's work": pull(6, NEW)
            | {"mergeable": [False], "somebody's": True},
            "another binding's, in conflict": pull(6, f"l9/binding/memory/{OTHER}")
            | {"mergeable": [False]},
            "opened by another run after this one began": pull(6, OLD)
            | {"created_at": "2026-12-02T06:42:00Z"},
        }
        for name, entry in cases.items():
            with self.subTest(name):
                hub = Hub(entry)
                self.run_engine(hub, state=converge.CONVERGED)
                self.assertEqual([], hub.done)

    def test_the_current_one_stays_open_while_main_lacks_it(self) -> None:
        hub = Hub(pull(6, NEW))
        [reached] = self.run_engine(hub, state=converge.DRIFTED)
        self.assertEqual(converge.PROPOSED, reached.state)
        self.assertEqual([], hub.done)

    def test_an_unproven_proposal_still_closes_its_predecessor(self) -> None:
        hub = Hub(pull(6, OLD, source=CONSUMER), pull(7, NEW, source=CONSUMER))
        why = converge._Unproven("unproven: no run")
        with mock.patch.object(converge, "_settle", return_value=(False, why)):
            [reached] = self.run_engine(hub, consumer=CONSUMER)
        self.assertEqual(converge.UNPROVEN, reached.state)
        self.assertEqual([("close", 6), ("comment", 6)], hub.done)

    def test_without_a_target_reached_nothing_is_asked(self) -> None:
        for name, options in {
            "blocked": {"state": converge.BLOCKED},
            "a dry run": {"dry_run": True},
        }.items():
            with self.subTest(name):
                hub = Hub(pull(6, OLD), refuses="/pulls")
                self.run_engine(hub, **options)
                self.assertEqual([], hub.done)
                self.assertEqual("", self.said.getvalue())

    def test_a_failed_request_changes_no_verdict(self) -> None:
        for refuses, left_open, said in (
            ("/pulls?state", [5, 6], "out-of-date proposals: GET"),
            ("PATCH /repos/Quantum-L9/.github/pulls/5", [5], f"{HEAD}; PATCH"),
            ("/issues/5/comments", [], f"{HEAD}; closed; POST"),
        ):  # fmt: skip
            with self.subTest(refuses):
                hub = Hub(pull(5, OLD), pull(6, OLD), refuses=refuses)
                [reached] = self.run_engine(hub, state=converge.CONVERGED)
                self.assertEqual(converge.CONVERGED, reached.state)
                self.assertEqual(left_open, list(hub.open))
                self.assertNotIn(("comment", 5), hub.done)
                self.assertIn(said, self.said.getvalue())

    def test_a_checkout_git_cannot_read_changes_no_verdict(self) -> None:
        hub = Hub(pull(6, OLD))
        broken = mock.Mock(side_effect=converge.writer.ApplyError("git failed"))
        [reached] = self.run_engine(hub, state=converge.CONVERGED, checked_out=broken)
        self.assertEqual(converge.CONVERGED, reached.state)
        self.assertEqual([], hub.done)
        self.assertIn(f"the target is {HEAD}; git failed", self.said.getvalue())

    def test_closing_one_does_not_hide_another_page(self) -> None:
        others = [pull(number, "claude/work") for number in range(100, 199)]
        hub = Hub(pull(5, OLD), *others, pull(6, OLD))
        self.run_engine(hub, state=converge.CONVERGED)
        self.assertEqual([number for number in range(100, 199)], list(hub.open))

    def test_cores_own_pins_keep_their_own_rule(self) -> None:
        # ``_close_superseded``, before the newer one is opened.
        hub = Hub(pull(6, OLD, source=CONSUMER))
        own = mock.Mock(id="core", klass=model.CORE_SELF)
        with mock.patch.object(converge, "_request", hub):
            converge._close_outdated(
                CONSUMER,
                "token",
                [verdict(own, converge.CONVERGED, HEAD)],
                "9999",
                pathlib.Path("."),
                None,
            )
        self.assertEqual([], hub.done)

    def test_no_binding_test_can_reach_github(self) -> None:
        # ``tests/bindings/__init__.py``: a run asks for, and closes, pull requests.
        with self.assertRaisesRegex(AssertionError, "no stand-in answers"):
            converge._request("GET", "https://api.github.com/repos/x/y", "token")

    def test_a_library_is_no_core_group(self) -> None:
        hub = Hub(pull(6, f"l9/binding/core-ref/{OTHER}"))
        self.run_engine(hub, LIBRARY, state=converge.CONVERGED)
        self.assertEqual([], hub.done)


if __name__ == "__main__":
    unittest.main()

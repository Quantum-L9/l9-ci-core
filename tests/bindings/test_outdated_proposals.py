"""The engine closes its own open proposals once their binding has another target.

In a held repository a person merges, so a proposal can still be open when the
next one arrives, or when somebody has put a newer pin on ``main`` by hand
(Cursor-Governance #2286 and #2295). Nobody merges the old one any more, and it
blocks every other pull request that touches the same lines.

GitHub is a stand-in that keeps the open pull requests. A closed one leaves the
list, as it does there.
"""

from __future__ import annotations

import contextlib
import io
import pathlib
import sys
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

HELD = "Quantum-L9/Cursor-Governance"
ENGINE = "core@invalid"
OLD = f"l9/binding/core/{OTHER}"
NEW = f"l9/binding/core/{HEAD}"


def commit(author: str = ENGINE, committer: str = ENGINE, parents: int = 1) -> dict:
    return {
        "parents": [{"sha": str(n)} for n in range(parents)],
        "commit": {"author": {"email": author}, "committer": {"email": committer}},
    }


def pull(number: int, branch: str, user: str = "Bot", source: str = HELD) -> dict:
    return {
        "number": number,
        "head": {"ref": branch, "sha": HEAD, "repo": {"full_name": source}},
        "base": {"ref": "main"},
        "user": {"type": user},
        "commits": [commit()],
    }


class Hub(GitHub):
    """The open pull requests, their commits, comments, and what gets closed."""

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
        if method == "GET" and "/commits?" in path:
            return 200, self.open[number]["commits"]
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


class OutdatedProposalTests(unittest.TestCase):
    def run_engine(
        self,
        hub: Hub,
        *bindings: dict,
        state: str = converge.DRIFTED,
        consumer: str = HELD,
        dry_run: bool = False,
    ) -> list[converge.Verdict]:
        def evaluate(
            binding: model.Binding, *_: object, **__: object
        ) -> converge.Verdict:
            return verdict(binding, state, HEAD)

        self.said = io.StringIO()
        with (
            mock.patch.object(converge, "evaluate", side_effect=evaluate),
            mock.patch.object(converge, "_live_main_converged", return_value=None),
            mock.patch.object(converge, "_remote_branch", return_value="e" * 40),
            mock.patch.object(converge, "_open_pull", return_value={"number": 7}),
            mock.patch.object(converge, "_request", hub),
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
        self.assertEqual([("comment", 6), ("close", 6)], hub.done)
        self.assertIn(f"`core` targets `{HEAD}` now (#7 already", hub.comments[0])
        self.assertIn(f"core: #6 closed: out of date, the target is {HEAD}",
                      self.said.getvalue())  # fmt: skip

    def test_so_is_one_that_main_overtook(self) -> None:
        # Somebody put the newer pin on main by hand, and merged main into it.
        old = pull(6, OLD)
        old["commits"].append(commit("person@l9", "noreply@github.com", parents=2))
        hub = Hub(old)
        [reached] = self.run_engine(hub, state=converge.CONVERGED)
        self.assertEqual(converge.CONVERGED, reached.state)
        self.assertEqual([("comment", 6), ("close", 6)], hub.done)

    def test_a_merged_one_closes_its_predecessor(self) -> None:
        hub = Hub(pull(6, OLD, source=CONSUMER), pull(7, NEW, source=CONSUMER))
        [reached] = self.run_engine(hub, consumer=CONSUMER)
        self.assertEqual(converge.MERGED, reached.state)
        self.assertEqual([("comment", 6), ("close", 6)], hub.done)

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
            "the current one": pull(6, NEW),
            "another binding's": pull(6, f"l9/binding/memory/{OTHER}"),
            "a person's": pull(6, OLD, user="User"),
            "a fork's": pull(6, OLD, source="somebody/Cursor-Governance"),
            "no binding branch": pull(6, "claude/work"),
            "with a commit of somebody else": pull(6, OLD)
            | {"commits": [commit(), commit("person@l9", "person@l9")]},
            "with somebody's change committed by the engine": pull(6, OLD)
            | {"commits": [commit(author="person@l9")]},
            "with the engine's commit amended": pull(6, OLD)
            | {"commits": [commit(committer="person@l9")]},
            "with commits nobody could read": pull(6, OLD) | {"commits": []},
        }
        for name, entry in cases.items():
            with self.subTest(name):
                hub = Hub(entry)
                self.run_engine(hub, state=converge.CONVERGED)
                self.assertEqual([], hub.done)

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
        for refuses in ("/pulls?state", "/commits?", "/comments", "PATCH"):
            with self.subTest(refuses):
                hub = Hub(pull(6, OLD), refuses=refuses)
                [reached] = self.run_engine(hub, state=converge.CONVERGED)
                self.assertEqual(converge.CONVERGED, reached.state)
                self.assertEqual([6], list(hub.open))
                self.assertIn("out-of-date proposals: ", self.said.getvalue())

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
                CONSUMER, "token", [verdict(own, converge.CONVERGED, HEAD)]
            )
        self.assertEqual([], hub.done)

    def test_a_library_is_no_core_group(self) -> None:
        hub = Hub(pull(6, f"l9/binding/core-ref/{OTHER}"))
        self.run_engine(hub, LIBRARY, state=converge.CONVERGED)
        self.assertEqual([], hub.done)


if __name__ == "__main__":
    unittest.main()

"""CI-CONVERGENCE N: a binding proposal merges when its CI completes.

``l9-bindings settle --pr N`` is the settle-only path: no planning, no
proposals, only the gate ``converge`` already runs (``_settle``, MC-A545). These
tests hold that it merges a green, current binding proposal at its live head,
and that red, pending, behind, held, contract, opted-out and non-binding pull
requests are left open and untouched.
"""

from __future__ import annotations

import io
import json
import pathlib
import sys
import unittest
import unittest.mock as mock
from contextlib import redirect_stdout

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))
if str(ROOT / "tests" / "bindings") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests" / "bindings"))

from l9_bindings import converge  # noqa: E402
from test_auto_merge import (  # noqa: E402
    CONSUMER,
    CONTRACT,
    CORE_REF,
    HEAD,
    LIBRARY,
    REQUIRED,
    SCAN,
    WORKFLOW,
    GitHub,
    parse,
)

MERGE = f"{converge.API}/repos/{CONSUMER}/pulls/7/merge"


class Proposal(GitHub):
    """The gate's fake, plus the pull request shape and files ``settle`` reads."""

    def __init__(
        self,
        *,
        branch: str = "l9/binding/sdk/1.2.3",
        source: str = CONSUMER,
        base: str = "main",
        author: str = "Bot",
        files: tuple[str, ...] = ("uv.lock",),
        **gate: object,
    ) -> None:
        super().__init__(**gate)  # type: ignore[arg-type]
        self.branch = branch
        self.source = source
        self.base = base
        self.author = author
        self.files = files

    def __call__(
        self, method: str, url: str, token: str, payload: dict | None = None
    ) -> tuple[int, object]:
        path = url.split("api.github.com", 1)[-1]
        if method == "GET" and path.endswith("/pulls/7"):
            self.calls.append((method, url, payload))
            return 200, {
                "state": self.state,
                "draft": False,
                "mergeable_state": self.mergeable,
                "user": {"type": self.author},
                "head": {
                    "sha": HEAD,
                    "ref": self.branch,
                    "repo": {"full_name": self.source},
                },
                "base": {"ref": self.base},
            }
        if method == "GET" and "/pulls/7/files" in path:
            self.calls.append((method, url, payload))
            return 200, [{"filename": name} for name in self.files]
        return super().__call__(method, url, token, payload)


def run(github: Proposal, *bindings: dict, consumer: str = CONSUMER):
    with mock.patch.object(converge, "_request", github):
        return converge.settle(parse(*bindings, consumer=consumer), "token", 7)


class SettleTests(unittest.TestCase):
    def test_a_green_current_binding_proposal_is_merged_at_its_live_head(
        self,
    ) -> None:
        github = Proposal()
        outcome = run(github, LIBRARY)
        self.assertEqual(converge.MERGED, outcome.state, outcome.detail)
        self.assertEqual(("sdk",), outcome.members)
        self.assertEqual(
            [(MERGE, {"sha": HEAD, "merge_method": "squash"})], github.writes()
        )

    def test_a_grouped_core_ref_proposal_merges_with_every_member(self) -> None:
        scan = {**CORE_REF, "id": "core-release-scan", "file": SCAN}
        github = Proposal(branch=f"l9/binding/core-ref/{HEAD}", files=(WORKFLOW, SCAN))
        outcome = run(github, CORE_REF, scan)
        self.assertEqual(converge.MERGED, outcome.state, outcome.detail)
        self.assertEqual(("core", "core-release-scan"), outcome.members)

    def test_a_lone_core_ref_proposal_merges(self) -> None:
        github = Proposal(branch=f"l9/binding/core/{HEAD}", files=(WORKFLOW,))
        outcome = run(github, CORE_REF)
        self.assertEqual(converge.MERGED, outcome.state, outcome.detail)
        self.assertEqual(("core",), outcome.members)

    def test_a_red_or_pending_proposal_stays_open(self) -> None:
        # A red or pending required check reads `blocked` (MC-A557: the gate
        # takes GitHub's merge verdict); any unclean or unknown state waits.
        for state in ("blocked", "unstable", "dirty", "unknown", None):
            with self.subTest(repr(state)):
                github = Proposal(mergeable=state)
                outcome = run(github, LIBRARY)
                self.assertEqual(converge.PROPOSED, outcome.state)
                self.assertIn("not clean", outcome.detail)
                self.assertIn(REQUIRED, outcome.detail)
                self.assertEqual([], github.writes())

    def test_a_behind_proposal_is_updated_never_merged(self) -> None:
        github = Proposal(behind=1)
        outcome = run(github, LIBRARY)
        self.assertEqual(converge.PROPOSED, outcome.state)
        self.assertNotIn(MERGE, [url for url, _ in github.writes()])

    def test_a_held_repository_is_never_merged(self) -> None:
        repository = "Quantum-L9/.github"
        github = Proposal(source=repository)
        outcome = run(github, LIBRARY, consumer=repository)
        self.assertEqual(converge.PROPOSED, outcome.state)
        self.assertIn("reserved to the Founder", outcome.detail)
        self.assertEqual([], github.writes())

    def test_cursor_governance_is_merged_once_green(self) -> None:
        # Founder decision 2026-12-24 (AGENTS.md section 91).
        repository = "Quantum-L9/Cursor-Governance"
        github = Proposal(source=repository)
        outcome = run(github, LIBRARY, consumer=repository)
        self.assertEqual(converge.MERGED, outcome.state, outcome.detail)

    def test_a_contract_or_opted_out_binding_is_never_merged(self) -> None:
        for name, binding, branch in (
            ("contract", CONTRACT, "l9/binding/memory/3.0.0"),
            (
                "opt-out",
                {**LIBRARY, "policy": {"auto_merge": False}},
                "l9/binding/sdk/1.2.3",
            ),
        ):
            with self.subTest(name):
                github = Proposal(branch=branch)
                outcome = run(github, binding)
                self.assertEqual(converge.PROPOSED, outcome.state)
                self.assertIn("does not auto-merge", outcome.detail)
                self.assertEqual([], github.writes())

    def test_a_non_binding_pull_request_is_ignored(self) -> None:
        for name, shape in {
            "other branch": {"branch": "feature/x"},
            "dependabot": {"branch": "dependabot/pip/x-1.0"},
            "fork": {"source": "someone/Constellation.Gate"},
            "other base": {"base": "release"},
            "human author": {"author": "User"},
            "undeclared binding": {"branch": "l9/binding/nope/1.0.0"},
            "no version": {"branch": "l9/binding/sdk"},
            "core-ref changing no declared file": {
                "branch": f"l9/binding/core-ref/{HEAD}",
                "files": ("README.md",),
            },
        }.items():
            with self.subTest(name):
                github = Proposal(**shape)  # type: ignore[arg-type]
                outcome = run(github, LIBRARY, CORE_REF)
                self.assertEqual(converge.IGNORED, outcome.state, outcome.detail)
                self.assertEqual([], github.writes())
                # Ignored before the gate: no merge-readiness reads at all.
                self.assertFalse(any("/compare/" in url for _, url, _ in github.calls))

    def test_a_closed_pull_request_is_ignored(self) -> None:
        github = Proposal(state="closed")
        outcome = run(github, LIBRARY)
        self.assertEqual(converge.IGNORED, outcome.state)
        self.assertEqual([], github.writes())

    def test_an_unreadable_pull_request_is_blocked_not_merged(self) -> None:
        def failing(*_: object, **__: object) -> tuple[int, object]:
            raise converge.writer.ApplyError("GET failed with HTTP 502")

        with mock.patch.object(converge, "_request", failing):
            outcome = converge.settle(parse(LIBRARY), "token", 7)
        self.assertEqual(converge.BLOCKED, outcome.state)


class CommandTests(unittest.TestCase):
    """``python3 -m tools.l9_bindings settle``: exit codes match ``converge``."""

    def main(self, outcome: converge.Settlement, *extra: str) -> tuple[int, str]:
        out = io.StringIO()
        with (
            mock.patch.object(
                converge.defaults, "resolve", return_value=parse(LIBRARY)
            ),
            mock.patch.object(converge, "settle", return_value=outcome) as called,
            redirect_stdout(out),
        ):
            code = converge.main(
                ["--token", "t", "--consumer", CONSUMER, "settle", "--pr", "7", *extra]
            )
        called.assert_called_once()
        self.assertEqual(7, called.call_args.args[2])
        return code, out.getvalue()

    def test_exit_codes(self) -> None:
        for state, expected in (
            (converge.MERGED, 0),
            (converge.IGNORED, 0),
            (converge.PROPOSED, 3),
            (converge.BLOCKED, 2),
        ):
            with self.subTest(state):
                code, _ = self.main(converge.Settlement(state, "why", ("sdk",)))
                self.assertEqual(expected, code)

    def test_json_output(self) -> None:
        _, out = self.main(
            converge.Settlement(converge.MERGED, "ok", ("sdk",)), "--json"
        )
        self.assertEqual(
            {"state": "merged", "detail": "ok", "members": ["sdk"]}, json.loads(out)
        )

    def test_settle_never_plans_or_proposes(self) -> None:
        github = Proposal()
        with (
            mock.patch.object(converge, "_request", github),
            mock.patch.object(converge, "evaluate") as evaluate,
            mock.patch.object(converge, "_pr") as propose,
            mock.patch.object(converge, "_git") as git,
        ):
            converge.settle(parse(LIBRARY), "token", 7)
        evaluate.assert_not_called()
        propose.assert_not_called()
        git.assert_not_called()


if __name__ == "__main__":
    unittest.main()

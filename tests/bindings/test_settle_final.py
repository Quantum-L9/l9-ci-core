"""A settle wait stops at once for a proposal that cannot turn green (2026-12-29).

Over 2026-12-22..29 the scheduled converge run held 51 of 803 jobs for the whole
2700 s wait on proposals whose workflows had already completed red, or that
conflicted with their base: nothing could change on those heads. Such a refusal
is final (``converge._Final``) and gets the deadline's verdict immediately.
These tests hold: red-and-complete and conflicted return without sleeping, with
the verdict the deadline gives; still running, not started, unreadable and
ambiguous keep waiting exactly as before; and no final proposal is ever merged
or closed.
"""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))
if str(ROOT / "tests" / "bindings") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests" / "bindings"))

from l9_bindings import converge  # noqa: E402
from test_auto_merge import HEAD, LIBRARY, REQUIRED  # noqa: E402
from test_settle import Proposal  # noqa: E402
from test_settle import run as settle_once  # noqa: E402
from test_settle_wait import Timeline, merges, run  # noqa: E402

CI = ".github/workflows/ci.yml"
LINT = ".github/workflows/lint.yml"
WAIT = converge.MAX_SETTLE_WAIT
CONFLICT = "merge conflict between base and head"


def workflow(path: str, status: str, conclusion: str | None = None) -> dict:
    return {
        "path": path,
        "status": status,
        "conclusion": conclusion,
        "created_at": "2026-12-29T00:00:00Z",
    }


RED = workflow(CI, "completed", "failure")
GREEN = workflow(LINT, "completed", "success")
RUNNING = workflow(LINT, "in_progress")
QUEUED = workflow(CI, "queued")


class Runs(Timeline):
    """A proposal whose workflow runs can change, fail to read, or not parse."""

    def __init__(
        self,
        states: list[str | None],
        *,
        listings: list[object] | None = None,
        update: str | None = None,
        **shape: object,
    ) -> None:
        super().__init__(states, **shape)
        self.listings = list(listings or [])
        self.update = update

    def __call__(
        self, method: str, url: str, token: str, payload: dict | None = None
    ) -> tuple[int, object]:
        if method == "GET" and "/actions/runs?head_sha=" in url and self.listings:
            self.calls.append((method, url, payload))
            listing = (
                self.listings.pop(0) if len(self.listings) > 1 else self.listings[0]
            )
            if isinstance(listing, Exception):
                raise listing
            return 200, listing  # type: ignore[return-value]
        if method == "PUT" and url.endswith("/update-branch") and self.update:
            self.calls.append((method, url, payload))
            raise converge.writer.ApplyError(f"PUT {url} failed with {self.update}")
        return super().__call__(method, url, token, payload)


def writes(github: Proposal) -> list[str]:
    """Every write but update-branch: a merge, a close, a comment."""
    return [
        url
        for method, url, _ in github.calls
        if method != "GET" and not url.endswith("/update-branch")
    ]


class FinalRefusalTests(unittest.TestCase):
    def assert_left_at_once(self, github: Proposal, *expected: str) -> None:
        verdicts, clock = run(github, LIBRARY, wait=WAIT)
        self.assertEqual([], clock.sleeps)
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        detail = verdicts[0].detail
        self.assertIn("#7 not merged after waiting 0s for its CI: ", detail)
        self.assertTrue(detail.endswith("; left for the next run"), detail)
        for text in expected:
            self.assertIn(text, detail)
        self.assertEqual([], writes(github))

    def assert_waited(self, github: Proposal) -> str:
        verdicts, clock = run(github, LIBRARY, wait=WAIT)
        self.assertEqual(WAIT, sum(clock.sleeps))
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        detail = verdicts[0].detail
        self.assertIn(f"#7 not merged after waiting {WAIT:g}s for its CI: ", detail)
        self.assertTrue(detail.endswith("; left for the next run"), detail)
        self.assertEqual([], writes(github))
        return detail

    # -- final: nothing can change on this head ---------------------------

    def test_red_and_complete_is_left_at_once_where_no_check_is_required(
        self,
    ) -> None:
        github = Runs(["unstable"], required=(), workflow_runs=[RED, GREEN])
        self.assert_left_at_once(
            github, f"#7 at {HEAD[:12]} has workflows not green: {CI}"
        )

    def test_red_and_complete_is_left_at_once_where_checks_are_required(
        self,
    ) -> None:
        for state in ("blocked", "unstable"):
            with self.subTest(state):
                github = Runs([state], workflow_runs=[RED, GREEN])
                self.assert_left_at_once(
                    github, f"is {state}, not clean", f"(required: {REQUIRED})"
                )

    def test_the_verdict_is_the_deadline_verdict_but_for_the_seconds(self) -> None:
        # The same refusal, final (red and complete) and not (its runs are
        # unreadable, so it is waited on): only the seconds differ.
        final = Runs(["blocked"], workflow_runs=[RED])
        verdicts, _ = run(final, LIBRARY, wait=WAIT)
        unread = Runs(["blocked"], listings=[converge.writer.ApplyError("lost")])
        waited = self.assert_waited(unread)
        self.assertEqual(
            waited, verdicts[0].detail.replace("waiting 0s", f"waiting {WAIT:g}s")
        )

    def test_a_cancelled_run_is_red(self) -> None:
        cancelled = workflow(CI, "completed", "cancelled")
        github = Runs(["unstable"], required=(), workflow_runs=[cancelled])
        self.assert_left_at_once(github, "workflows not green")

    def test_a_conflicted_proposal_is_left_at_once(self) -> None:
        for required in ((REQUIRED,), ()):
            with self.subTest(required=required):
                github = Runs(["dirty"], required=required, workflow_runs=[GREEN])
                self.assert_left_at_once(github, "it conflicts with its base")

    def test_an_update_branch_merge_conflict_is_left_at_once(self) -> None:
        # Enrichment.Inference.Engine #641: behind, and GitHub cannot merge the
        # base in. It was asked every 30 seconds for 45 minutes.
        github = Runs(["dirty"], behind=3, update=f"HTTP 422: {CONFLICT}")
        self.assert_left_at_once(github, f"HTTP 422: {CONFLICT}")
        updates = [u for _, u, _ in github.calls if u.endswith("/update-branch")]
        self.assertEqual(2, len(updates))  # the run's first look, then one poll

    def test_red_after_running_ends_the_wait_then(self) -> None:
        # The first look and the first poll see it running; the second poll
        # sees it complete and red.
        github = Runs(
            ["unstable"],
            required=(),
            listings=[
                {"workflow_runs": [workflow(CI, "in_progress")]},
                {"workflow_runs": [workflow(CI, "in_progress")]},
                {"workflow_runs": [RED]},
            ],
        )
        verdicts, clock = run(github, LIBRARY, wait=WAIT)
        self.assertEqual([converge.SETTLE_POLL_SECONDS], clock.sleeps)
        self.assertIn("not merged after waiting 30s for its CI", verdicts[0].detail)
        self.assertIn("workflows not green", verdicts[0].detail)
        self.assertEqual([], writes(github))

    # -- not final: waited on exactly as before ---------------------------

    def test_still_running_is_waited_on(self) -> None:
        github = Runs(["unstable"], required=(), workflow_runs=[GREEN, QUEUED])
        self.assertIn("workflows still running", self.assert_waited(github))

    def test_red_with_another_workflow_still_running_is_waited_on(self) -> None:
        for required in ((REQUIRED,), ()):
            with self.subTest(required=required):
                github = Runs(
                    ["blocked"], required=required, workflow_runs=[RED, RUNNING]
                )
                self.assert_waited(github)

    def test_checks_that_have_not_started_are_waited_on(self) -> None:
        # Right after a push or an update-branch: no run yet, or only queued.
        for runs in ([], [QUEUED]):
            for required in ((REQUIRED,), ()):
                with self.subTest(runs=runs, required=required):
                    github = Runs(
                        ["blocked"],
                        required=required,
                        listings=[{"workflow_runs": runs}],
                    )
                    self.assert_waited(github)

    def test_unreadable_runs_are_waited_on(self) -> None:
        lost = converge.writer.ApplyError("GET runs failed with HTTP 502")
        for listing in (lost, {"workflow_runs": None}, ["not", "a", "listing"]):
            with self.subTest(listing=repr(listing)):
                self.assert_waited(Runs(["blocked"], listings=[listing]))
        # Where no check is required the runs are the gate's own evidence.
        github = Runs(["clean"], required=(), listings=[{"workflow_runs": None}])
        self.assertIn("are unreadable", self.assert_waited(github))

    def test_ambiguous_states_are_waited_on(self) -> None:
        # All green and complete, yet not clean: another rule, or not computed.
        for state in ("blocked", "unstable", "unknown", "draft", None):
            with self.subTest(repr(state)):
                self.assert_waited(Runs([state], workflow_runs=[GREEN]))
        # A red run does not make a state final that says nothing of checks.
        for state in ("unknown", None):
            with self.subTest(f"red, {state!r}"):
                self.assert_waited(Runs([state], workflow_runs=[RED]))

    def test_an_update_branch_that_fails_otherwise_is_waited_on(self) -> None:
        for failure in (
            "HTTP 422: expected head sha didn't match current head ref",
            "HTTP 502: Bad Gateway",
            f"HTTP 500: {CONFLICT}",
        ):
            with self.subTest(failure):
                github = Runs(["dirty"], behind=1, update=failure)
                self.assertIn(failure, self.assert_waited(github))

    def test_an_updated_branch_is_waited_on(self) -> None:
        # A stale `dirty` on a behind proposal whose update succeeds: the new
        # head's checks have not started.
        github = Runs(["dirty"], behind=1, workflow_runs=[RED])
        self.assert_waited(github)

    # -- the gate itself ---------------------------------------------------

    def test_green_still_merges(self) -> None:
        for required in ((REQUIRED,), ()):
            with self.subTest(required=required):
                github = Runs(
                    ["blocked", "blocked", "blocked", "clean"],
                    required=required,
                    listings=[
                        {"workflow_runs": [RUNNING]},
                        {"workflow_runs": [RUNNING]},
                        {"workflow_runs": [GREEN]},
                    ],
                )
                verdicts, clock = run(github, LIBRARY, wait=WAIT)
                self.assertEqual([converge.MERGED], [v.state for v in verdicts])
                self.assertEqual(1, len(merges(github)))

    def test_settle_reports_final_and_prints_what_it_printed(self) -> None:
        red = settle_once(Proposal(mergeable="blocked", workflow_runs=[RED]), LIBRARY)
        self.assertEqual(converge.PROPOSED, red.state)
        self.assertTrue(red.final)
        self.assertEqual({"state", "detail", "members"}, set(red.as_dict()))
        pending = settle_once(Proposal(mergeable="blocked"), LIBRARY)
        self.assertFalse(pending.final)
        self.assertEqual(red.detail, pending.detail)
        merged = settle_once(Proposal(), LIBRARY)
        self.assertEqual(converge.MERGED, merged.state)
        self.assertFalse(merged.final)


if __name__ == "__main__":
    unittest.main()
